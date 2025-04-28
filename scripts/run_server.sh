#!/bin/bash
source /home/ubuntu/.bashrc
source /home/ubuntu/$1.env
SHERPA_ENVIRONMENT=$1 /home/ubuntu/env/bin/uvicorn webserver.asgi:application --host 127.0.0.1 --port 8001 --timeout-keep-alive 600 --workers 4
