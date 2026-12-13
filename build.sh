#!/usr/bin/env bash
# Render build step: install, collect static files, create the database and
# load the fuel stations (offline, ~4 s; no API calls).
set -o errexit

pip install --upgrade pip
pip install -r requirements.txt
python manage.py collectstatic --no-input
python manage.py migrate --no-input
python manage.py load_stations
