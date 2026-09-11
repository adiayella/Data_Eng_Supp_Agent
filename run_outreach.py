"""Launcher for the client outreach & research tool:  python3 run_outreach.py"""
from outreach_agent import create_app

if __name__ == "__main__":
    create_app().run(debug=True, port=8090)
