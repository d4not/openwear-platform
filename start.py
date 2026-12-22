#!/usr/bin/env python3
"""Instala lo necesario la primera vez y arranca OpenWear. Uso: python start.py"""
import os
import subprocess
import sys
import venv
from pathlib import Path

if sys.version_info < (3, 10):
    sys.exit("OpenWear necesita Python 3.10 o superior: https://www.python.org/downloads/")

SERVER = Path(__file__).resolve().parent / "openwear-server"
VENV = SERVER / ".venv"
PYTHON = VENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
REQUIREMENTS = SERVER / "requirements.txt"
INSTALLED = VENV / "installed.txt"

wanted = REQUIREMENTS.read_text(encoding="utf-8")
try:
    if not INSTALLED.exists() or INSTALLED.read_text(encoding="utf-8") != wanted:
        print("Preparando OpenWear (solo la primera vez, puede tardar unos minutos)...", flush=True)
        venv.create(VENV, with_pip=True, clear=True)
        subprocess.check_call([PYTHON, "-m", "pip", "install", "--disable-pip-version-check", "-r", REQUIREMENTS])
        INSTALLED.write_text(wanted, encoding="utf-8")
except subprocess.CalledProcessError:
    sys.exit("No se pudo instalar. Revisa tu conexión a internet. En Debian/Ubuntu: sudo apt install python3-venv")

env = {"OPENWEAR_OPEN": "1", **os.environ}
try:
    sys.exit(subprocess.call([PYTHON, "-X", "utf8", "main.py"], cwd=SERVER, env=env))
except KeyboardInterrupt:
    pass
