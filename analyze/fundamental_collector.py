"""
펀더멘털 데이터 수집 배치 프로그램
네이버 증권 JSON API에서 PER, PBR, ROE, 부채비율 등을 수집하여 DB에 저장

사용법:
  python fundamental_collector.py --daily         # 일일 배치 (300종목) - 주 1회 실행 권장
  python fundamental_collector.py --test          # 테스트 모드 (5종목)
  python fundamental_collector.py --stocks 50     # 50종목만
"""
import sys
import os
import re
import calendar
import time
import argparse
from datetime import date, datetime
from typing import Dict, List, Optional
import logging

# analyze 디렉토리의 모듈들 import
sys.path.insert(0, os.path.join(os.path.dirname(__file__), 'analyze'))

from data_fetcher import DataFetcher
from db_manager import DBManager
from stock_universe import fetch_top_stocks

try:
    import yaml
    import requests
except ImportError as e:
    print(f"❌ 필수 패키지가 없습니다: {e}")
    print("💡 설치: pip install PyYAML requests")
    sys.exit(1)


class ConfigManager:
    """설정 관리 클래스"""
    
    def __init__(self, config_path="config.yaml"):
        self.config_path = config_path
        self.config = {}
        self.load_config()
    
    def load_config(self):
        try:
            with open(self.config_path, 'r', encoding='utf-8') as f:
                self.config = yaml.safe_load(f)
            
            if not self.config:
                print(f"⚠️ {self.config_path} 파일이 비어있거나 형식이 잘못되었습니다.")
                sys.exit(1)
                
        except FileNotFoundError:
            print(f"❌ 설정 파일 {self.config_path}을 찾을 수 없습니다.")
            sys.exit(1)
    
    def get_database_config(self):
        db_config = self.config.get('database', {})
        if not db_config:
            print("❌ config.yaml에 'database' 섹션이 없습니다.")
            sys.exit(1)
        return db_config
    
    def get_batch_config(self):
        return self.config.get('batch', {
            'retry_count': 3,
            'api_delay': 0.5,  # 네이버 크롤링은 좀 더 여유있게
        })


class FundamentalCollector:
    """펀더멘털 데이터 수집 클래스"""
    
    def __init__(self, max_stocks: int = None, test_mode: bool = False, historical_mode: bool = False):
        """
        초기화
        
        Args:
            max_stocks: 수집할 최대 종목 수 (None이면 전체)
            test_mode: 테스트 모드 (True면 5종목)
            historical_mode: 과거 데이터 수집 모드 (True면 연간·분기 데이터 수집)
        """
        # 로거 설정
        self.setup_logger()
        
        # 모드 설정
        self.historical_mode = historical_mode
        
        # 테스트 모드 설정
        if test_mode:
            self.max_stocks = 5
            mode_msg = "과거 연간·분기 데이터" if historical_mode else "당일 데이터"
            self.logger.info(f"🧪 테스트 모드 활성화: 5종목만 수집 ({mode_msg})")
        else:
            self.max_stocks = max_stocks
        
        # 설정 로드
        self.config_manager = ConfigManager()
        self.db_config = self.config_manager.get_database_config()
        self.batch_config = self.config_manager.get_batch_config()
        
        # DataFetcher 초기화 (종목 리스트 조회용)
        self.data_fetcher = DataFetcher()
        
        # DB 매니저 초기화
        self.db_manager = DBManager(self.db_config, self.logger)
        
        # 통계
        self.stats = {
            'total_stocks': 0,
            'success_stocks': 0,
            'fail_stocks': 0,
            'partial_stocks': 0,  # 일부 데이터만 수집된 종목
        }
    
    def setup_logger(self):
        """로거 설정"""
        log_dir = "logs"
        os.makedirs(log_dir, exist_ok=True)
        
        log_file = os.path.join(log_dir, f"fundamental_batch_{datetime.now().strftime('%Y%m%d')}.log")
        
        self.logger = logging.getLogger(__name__)
        self.logger.setLevel(logging.INFO)
        
        # 기존 핸들러 제거
        if self.logger.hasHandlers():
            self.logger.handlers.clear()
        
        # 파일 핸들러
        file_handler = logging.FileHandler(log_file, encoding='utf-8')
        file_handler.setLevel(logging.INFO)
        
        # 콘솔 핸들러
        console_handler = logging.StreamHandler()
        console_handler.setLevel(logging.INFO)
        
        # 포맷 설정
        formatter = logging.Formatter('%(asctime)s [%(levelname)s] %(message)s')
        file_handler.setFormatter(formatter)
        console_handler.setFormatter(formatter)
        
        self.logger.addHandler(file_handler)
        self.logger.addHandler(console_handler)
    
    def get_top_stocks(self) -> Dict[str, str]:
        """시가총액 상위 종목 조회 (DataFetcher 활용)"""
        max_stocks = self.max_stocks if self.max_stocks else 300
        self.logger.info(f"📊 시가총액 상위 {max_stocks}개 종목 조회 시작...")
        
        try:
            exclude_keywords = ["KODEX", "TIGER", "PLUS", "ACE", "ETF", "ETN", "리츠", "스팩", "커버드"]
            
            # 시가총액 상위 종목 (코스피+코스닥 통합)
            stocks = fetch_top_stocks(max_stocks, exclude_keywords)
            self.market_caps = {s['code']: s['market_cap'] for s in stocks}
            result = {s['code']: s['name'] for s in stocks}
            
            self.logger.info(f"✅ {len(result)}개 종목 조회 완료")
            return result
            
        except Exception as e:
            self.logger.error(f"❌ 종목 리스트 조회 실패: {e}")
            return {}
    
    def _fetch_json(self, stock_code: str, path: str) -> Dict:
        """네이버 증권 JSON API 호출 (일시적 오류는 재시도)"""
        url = f"https://m.stock.naver.com/api/stock/{stock_code}/{path}"
        retry_count = self.batch_config.get('retry_count', 3)
        for attempt in range(1, retry_count + 1):
            try:
                response = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=10)
                response.raise_for_status()
                return response.json()
            except (requests.RequestException, ValueError):
                if attempt >= retry_count:
                    raise
                time.sleep(attempt)
    
    def _fetch_finance(self, stock_code: str, period_type: str) -> Dict[date, Dict]:
        """재무 지표 조회 (period_type: 'annual' 또는 'quarter')
        
        Returns:
            Dict: {결산월 말일: {per, pbr, roe, debt_ratio}} - 추정치(컨센서스)는 제외
        """
        info = self._fetch_json(stock_code, f"finance/{period_type}").get("financeInfo") or {}
        rows = {row["title"]: row["columns"] for row in info.get("rowList") or []}
        labels = {"per": "PER", "pbr": "PBR", "roe": "ROE", "debt_ratio": "부채비율"}
        
        result = {}
        for column in info.get("trTitleList") or []:
            if column.get("isConsensus") != "N":
                continue
            key = column["key"]  # "202512" 형식
            year, month = int(key[:4]), int(key[4:6])
            period_end = date(year, month, calendar.monthrange(year, month)[1])
            values = {
                field: self._extract_float((rows.get(label, {}).get(key) or {}).get("value"))
                for field, label in labels.items()
            }
            if any(v is not None for v in values.values()):
                result[period_end] = values
        return result
    
    def collect_fundamental_data(self, stock_code: str, stock_name: str) -> Optional[Dict]:
        """당일 시점 펀더멘털 데이터 수집
        
        PER, PBR: 네이버 증권의 현재 값
        ROE, 부채비율: 가장 최근 확정 연간 실적
        """
        try:
            summary = self._fetch_json(stock_code, "integration")
            infos = {i["code"]: i.get("value") for i in summary.get("totalInfos") or []}
            
            annual = self._fetch_finance(stock_code, "annual")
            latest = annual[max(annual)] if annual else {}
            
            # 시가총액(원)은 종목 목록 값 사용, 상장주식수는 같은 시점 종가로 역산
            market_cap = self.market_caps.get(stock_code) or None
            listed_shares = None
            deals = summary.get("dealTrendInfos") or []
            close_price = self._extract_float(deals[0].get("closePrice")) if deals else None
            if market_cap and close_price:
                listed_shares = round(market_cap / close_price)
            
            data = {
                "stock_code": stock_code,
                "trade_date": date.today(),
                "per": self._extract_float(infos.get("per")),
                "pbr": self._extract_float(infos.get("pbr")),
                "roe": latest.get("roe"),
                "debt_ratio": latest.get("debt_ratio"),
                "market_cap": market_cap,
                "listed_shares": listed_shares
            }
            
            # 재무 지표가 하나도 없으면 저장하지 않음
            if all(data[k] is None for k in ("per", "pbr", "roe", "debt_ratio")):
                self.logger.warning(f"  ⚠️ {stock_name}: 데이터 없음")
                return None
            return data
            
        except Exception as e:
            self.logger.error(f"❌ {stock_name}({stock_code}) 조회 실패: {e}")
            return None
    
    def collect_historical_fundamental_data(self, stock_code: str, stock_name: str) -> List[Dict]:
        """과거 연간 및 분기 펀더멘털 데이터 수집
        
        DB 키가 (종목코드, 날짜)이므로 결산월이 겹치면 연간 값을 저장합니다.
        trade_date는 결산월 말일이며 공시일이 아닙니다.
        """
        try:
            periods = self._fetch_finance(stock_code, "quarter")
            periods.update(self._fetch_finance(stock_code, "annual"))
            
            if not periods:
                self.logger.warning(f"  ⚠️ {stock_name}: 과거 데이터 없음")
            
            return [
                {"stock_code": stock_code, "trade_date": period_end, **values,
                 "market_cap": None, "listed_shares": None}
                for period_end, values in sorted(periods.items())
            ]
            
        except Exception as e:
            self.logger.error(f"❌ {stock_name}({stock_code}) 과거 데이터 수집 실패: {e}")
            return []
    
    def _extract_float(self, text: Optional[str]) -> Optional[float]:
        """"1,234.5배" 같은 문자열에서 숫자 추출 (없으면 None)"""
        if not text:
            return None
        try:
            return float(re.sub(r"[,%배원\s]", "", text))
        except ValueError:
            return None
    
    def save_to_db(self, data: Dict) -> bool:
        """DB에 펀더멘털 데이터 저장"""
        try:
            if not data:
                return False
            
            # 🆕 추가: stock_info 테이블에 종목 정보 먼저 저장
            stock_code = data.get('stock_code')
            stock_name = self.current_stock_name  # 클래스 변수로 저장된 종목명
            
            if not self.db_manager.upsert_stock_info(stock_code, stock_name):
                self.logger.warning(f"⚠️ {stock_name}({stock_code}): stock_info 저장 실패")
            
            # fundamental_data 테이블에 INSERT/UPDATE
            success = self.db_manager.upsert_fundamental_data(data)
            
            if success:
                self.db_manager.commit()
                return True
            else:
                self.db_manager.rollback()
                return False
                
        except Exception as e:
            self.logger.error(f"❌ DB 저장 실패 ({data.get('stock_code')}): {e}")
            self.db_manager.rollback()
            return False
    
    def run(self):
        """배치 실행"""
        start_time = datetime.now()
        batch_id = 0
        
        try:
            mode_name = "과거 연간·분기 데이터" if self.historical_mode else "당일 데이터"
            self.logger.info("="*70)
            self.logger.info(f"🚀 펀더멘털 데이터 수집 배치 시작 ({mode_name})")
            self.logger.info("="*70)
            
            # DB 연결
            if not self.db_manager.connect():
                raise Exception("데이터베이스 연결 실패")
            
            # 테이블 생성 (fundamental_data 테이블 포함)
            self.db_manager.create_tables()
            
            # 배치 시작 기록
            batch_type = 'FUNDAMENTAL_HISTORICAL' if self.historical_mode else 'FUNDAMENTAL_COLLECTION'
            batch_id = self.db_manager.start_batch(batch_type)
            
            # 종목 리스트 조회
            stock_list = self.get_top_stocks()
            if not stock_list:
                raise Exception("종목 리스트 조회 실패")
            
            self.stats['total_stocks'] = len(stock_list)
            
            # 각 종목별 데이터 수집
            api_delay = self.batch_config.get('api_delay', 0.5)
            
            self.logger.info(f"📈 수집 대상: {len(stock_list)}개 종목 ({mode_name})")
            
            for idx, (stock_code, stock_name) in enumerate(stock_list.items(), 1):
                try:
                    self.logger.info(f"\n[{idx}/{len(stock_list)}] {stock_name}({stock_code}) 처리 중...")
                    
                    # 현재 종목명 저장 (save_to_db에서 사용)
                    self.current_stock_name = stock_name

                    if self.historical_mode:
                        # 과거 연간·분기 데이터 수집
                        data_list = self.collect_historical_fundamental_data(stock_code, stock_name)
                        
                        if data_list:
                            success_count = 0
                            for data in data_list:
                                if self.save_to_db(data):
                                    success_count += 1
                            
                            if success_count == len(data_list):
                                self.stats['success_stocks'] += 1
                                self.logger.info(f"✅ {stock_name}: {success_count}개 분기 저장 완료")
                            elif success_count > 0:
                                self.stats['partial_stocks'] += 1
                                self.logger.info(f"⚠️ {stock_name}: {success_count}/{len(data_list)}개 분기 저장")
                            else:
                                self.stats['fail_stocks'] += 1
                        else:
                            self.stats['fail_stocks'] += 1
                    else:
                        # 당일 데이터 수집
                        data = self.collect_fundamental_data(stock_code, stock_name)
                        
                        if data:
                            # 수집된 데이터 항목 수 확인
                            collected_count = sum(1 for k, v in data.items() 
                                                 if k not in ['stock_code', 'trade_date'] and v is not None)
                            
                            # DB 저장
                            if self.save_to_db(data):
                                if collected_count == 6:  # 모든 데이터 수집
                                    self.stats['success_stocks'] += 1
                                    self.logger.info(f"✅ {stock_name}: 완전 수집 ({collected_count}/6)")
                                else:  # 일부만 수집
                                    self.stats['partial_stocks'] += 1
                                    self.logger.info(f"⚠️ {stock_name}: 부분 수집 ({collected_count}/6)")
                            else:
                                self.stats['fail_stocks'] += 1
                        else:
                            self.stats['fail_stocks'] += 1
                    
                    # API 호출 간격 (네이버 서버 부하 방지)
                    time.sleep(api_delay)
                    
                    # 진행상황 출력
                    if idx % 10 == 0:
                        self.logger.info(f"📊 진행률: {idx}/{len(stock_list)} ({idx/len(stock_list)*100:.1f}%)")
                    
                except Exception as e:
                    self.logger.error(f"❌ {stock_name}({stock_code}) 처리 실패: {e}")
                    self.stats['fail_stocks'] += 1
                    continue
            
            # 결과 출력
            self.print_summary(start_time)
            
            # 한 종목도 저장하지 못하면 실패로 처리
            if self.stats['success_stocks'] + self.stats['partial_stocks'] == 0:
                raise Exception("수집에 성공한 종목이 없습니다")
            
            # 배치 종료 기록
            self.db_manager.end_batch(
                batch_id, 'SUCCESS',
                self.stats['total_stocks'],
                self.stats['success_stocks'] + self.stats['partial_stocks'],
                self.stats['fail_stocks']
            )
            
            return True
            
        except Exception as e:
            self.logger.error(f"❌ 배치 실행 실패: {e}")
            
            if batch_id:
                self.db_manager.end_batch(
                    batch_id, 'FAIL',
                    self.stats['total_stocks'],
                    self.stats['success_stocks'] + self.stats['partial_stocks'],
                    self.stats['fail_stocks'],
                    str(e)
                )
            
            return False
            
        finally:
            self.db_manager.disconnect()
    
    def print_summary(self, start_time: datetime):
        """결과 요약 출력"""
        elapsed = datetime.now() - start_time
        
        self.logger.info("\n" + "="*70)
        self.logger.info("📊 배치 실행 결과")
        self.logger.info("="*70)
        self.logger.info(f"📋 수집 대상: {self.stats['total_stocks']}개 종목")
        self.logger.info(f"⏱️  소요 시간: {elapsed}")
        self.logger.info(f"✅ 완전 수집: {self.stats['success_stocks']}개 (6/6)")
        self.logger.info(f"⚠️ 부분 수집: {self.stats['partial_stocks']}개 (일부만)")
        self.logger.info(f"❌ 실패: {self.stats['fail_stocks']}개")
        
        if self.stats['total_stocks'] > 0:
            total_success = self.stats['success_stocks'] + self.stats['partial_stocks']
            success_rate = total_success / self.stats['total_stocks'] * 100
            self.logger.info(f"📊 성공률: {success_rate:.1f}% (부분 수집 포함)")
        
        self.logger.info("="*70)


def main():
    """메인 실행 함수"""
    parser = argparse.ArgumentParser(
        description='펀더멘털 데이터 수집 배치 프로그램',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
사용 예시:
  # 일일 배치 (300종목, 당일 데이터) - 주 1회 실행 권장
  python fundamental_collector.py --daily

  # 과거 데이터 수집 (300종목, 연간·분기) - 초기 구축 시 1회만
  python fundamental_collector.py --historical --stocks 300

  # 테스트 모드 (5종목, 당일 데이터)
  python fundamental_collector.py --test

  # 테스트 모드 (5종목, 연간·분기 데이터)
  python fundamental_collector.py --historical --test

  # 50종목만 수집
  python fundamental_collector.py --stocks 50

  # 전체 실행 (300종목, 당일 데이터)
  python fundamental_collector.py
        """
    )
    
    parser.add_argument(
        '--test',
        action='store_true',
        help='테스트 모드 (5종목만 수집)'
    )
    
    parser.add_argument(
        '--stocks',
        type=int,
        metavar='N',
        help='수집할 종목 수 (기본값: 300)'
    )
    
    parser.add_argument(
        '--yes', '-y',
        action='store_true',
        help='확인 프롬프트 건너뛰기'
    )
    
    parser.add_argument(
        '--daily',
        action='store_true',
        help='일일 배치 모드 (300종목, 당일 시점 데이터)'
    )
    
    parser.add_argument(
        '--historical',
        action='store_true',
        help='과거 데이터 수집 모드 (연간·분기 데이터 수집, 초기 구축용)'
    )
    
    args = parser.parse_args()
    
    try:
        # 일일 배치 모드 처리
        if args.daily:
            print("\n📅 일일 배치 모드로 실행합니다.")
            print("   - 종목 수: 300개 (코스피+코스닥)")
            print("   - 수집 항목: PER, PBR, ROE, 부채비율, 시가총액, 상장주식수")
            print("   - 수집 기간: 당일 1일치")
            args.stocks = None  # 전체 종목
            args.yes = True  # 자동 실행
        
        # 설정 출력
        if args.historical:
            mode_msg = "과거 연간·분기 데이터"
            print(f"\n🕒 과거 데이터 수집 모드 ({mode_msg})")
            if args.test:
                print("   - 종목 수: 5개 (테스트)")
            else:
                stocks_msg = f"{args.stocks}개" if args.stocks else "300개 (코스피+코스닥)"
                print(f"   - 종목 수: {stocks_msg}")
            print("   - 수집 항목: PER, PBR, ROE, 부채비율 (분기별)")
            print("   ⚠️  주의: 초기 구축 시에만 1회 실행하세요")
        elif args.test:
            print("\n🧪 테스트 모드로 실행합니다.")
            print("   - 종목 수: 5개")
            print("   - 수집 기간: 당일 1일치")
        elif not args.daily:
            stocks_msg = f"{args.stocks}개" if args.stocks else "300개 (코스피+코스닥)"
            print(f"\n📊 배치 실행 설정:")
            print(f"   - 종목 수: {stocks_msg}")
            print("   - 수집 기간: 당일 1일치")
        
        # 확인 프롬프트 (테스트 모드나 --yes 옵션이 아닐 때만)
        if not args.test and not args.yes:
            print("\n시작하려면 Enter를 누르세요 (취소: Ctrl+C)...")
            input()
        
        # Collector 생성 및 실행
        collector = FundamentalCollector(
            max_stocks=args.stocks,
            test_mode=args.test,
            historical_mode=args.historical
        )
        
        success = collector.run()
        
        if success:
            print("\n✅ 배치 실행 완료!")
            return 0
        else:
            print("\n❌ 배치 실행 실패!")
            return 1
            
    except KeyboardInterrupt:
        print("\n⚠️ 사용자에 의해 중단되었습니다.")
        return 1
    except Exception as e:
        print(f"\n❌ 심각한 오류 발생: {e}")
        import traceback
        traceback.print_exc()
        return 1


if __name__ == "__main__":
    sys.exit(main())

