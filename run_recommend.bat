@echo off
cd /d d:\python\stockx
set PYTHONIOENCODING=utf-8
set PYTHONUTF8=1
python -m stockx.recommend_pool --apply %1 %2 %3