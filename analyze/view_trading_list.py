"""
관심종목 추천 결과(trading_list.json) 웹 뷰어

실행: python view_trading_list.py  (종료: Ctrl+C)
.env, 토큰 파일이 노출되지 않도록 아래 두 파일만 제공합니다.
"""
import argparse
import os
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
FILES = {
    "/": ("trading_list.html", "text/html"),
    "/trading_list.json": ("trading_list.json", "application/json"),
}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        entry = FILES.get(self.path.split("?")[0])
        if not entry:
            self.send_error(404)
            return
        try:
            with open(os.path.join(BASE_DIR, entry[0]), "rb") as f:
                body = f.read()
        except OSError:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", f"{entry[1]}; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)


def main():
    parser = argparse.ArgumentParser(description="관심종목 추천 결과 뷰어")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true", help="브라우저를 자동으로 열지 않음")
    args = parser.parse_args()

    # 이 컴퓨터에서만 접속 가능
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    url = f"http://127.0.0.1:{args.port}/"
    print(f"📊 {url} (종료: Ctrl+C)")
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
