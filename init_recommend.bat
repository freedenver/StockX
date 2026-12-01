@echo off
cd /d d:\python\stockx
set PYTHONIOENCODING=utf-8
set PYTHONUTF8=1
python init_db_and_recommend.py %1 %2 %3