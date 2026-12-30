"""Convenience launcher:  python run.py  [--port 8000] [--reload]"""
import argparse

import uvicorn

parser = argparse.ArgumentParser()
parser.add_argument("--host", default="127.0.0.1")
parser.add_argument("--port", type=int, default=8000)
parser.add_argument("--reload", action="store_true")
args = parser.parse_args()

uvicorn.run("backend.app.main:app", host=args.host, port=args.port, reload=args.reload)
