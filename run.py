"""Convenience launcher for the dashboard: python run.py"""
from perfora_ledger.dashboard import create_app

if __name__ == "__main__":
    create_app().run(debug=True, port=8080)
