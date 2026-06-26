"""
main.py — Delta-Grid Dynamic Hedge System
Entry point.

Launches the interactive 7-panel dashboard for the HedgeEngine v3 backtester.
Run:
    python main.py
"""

import sys
import os

# Ensure the root directory is in path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from visualization.dashboard import Dashboard
from core.payoff_curve import PayoffCurve

def main():
    print("=" * 60)
    print("Delta-Grid Dynamic Hedge System — Backtester v3")
    print("Initializing...")
    
    # Build the locked payoff curve using config parameters
    curve = PayoffCurve()
    
    # Launch the dashboard
    dashboard = Dashboard(curve)
    dashboard.show()

if __name__ == "__main__":
    main()
