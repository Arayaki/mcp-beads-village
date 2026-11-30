@echo off
rem Dev server for this checkout. The workspace is the folder of this file.
cd /d "%~dp0"
python -m beads_village.server
