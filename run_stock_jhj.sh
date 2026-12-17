#!/bin/bash
cd /Volumes/SSD/RESTAPI/analyze
/Volumes/SSD/RESTAPI/venv311/bin/python \
   /Volumes/SSD/RESTAPI/analyze/run_score_ranking.py --universe 300 --top-n 30  >>/Users/jsshin/cron.log 2>&1
