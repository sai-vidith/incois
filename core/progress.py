import os
import sys
import json
from datetime import datetime

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

STATUS_FILE = os.path.join(ROOT_DIR, "status.json")
LOG_FILE = os.path.join(ROOT_DIR, "pipeline_log.txt")

class ProgressManager:
    """Handles logging and machine-readable status updates for the dashboard."""
    def __init__(self):
        self.state = {}
        
    def log(self, message: str, level: str = "INFO"):
        """Writes a timestamped log to the pipeline log file and prints to console."""
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        
        # Prefix based on standard keywords
        prefix = "  "
        if "Started" in message: prefix = ">>"
        elif "Error" in message or level == "ERROR": prefix = "!!"
        elif "Warning" in message or level == "WARNING": prefix = "**"
        elif "Complete" in message: prefix = "OK"
        elif "Extract" in message: prefix = "EX"
        elif "Translate" in message: prefix = "TR"
        elif "Detect" in message: prefix = "DT"
        elif "Pause" in message or "Sleep" in message: prefix = "ZZ"
        
        # Strip existing emojis to prevent duplication
        clean_msg = message
        for emoji in ["\U0001f680", "\u274c", "\u26a0\ufe0f", "\u2705", "\U0001f4d6", "\U0001f310", "\U0001f50d", "\U0001f4a4", "\U0001f4c2", "\U0001f4ca", "\U0001f4dd"]:
            clean_msg = clean_msg.replace(emoji, "").strip()
            
        log_entry = f"[{timestamp}] {prefix} {clean_msg}"
        try:
            print(log_entry)
        except UnicodeEncodeError:
            # Windows console can't handle emojis — strip them
            safe = log_entry.encode("ascii", "replace").decode("ascii")
            print(safe)
        
        try:
            with open(LOG_FILE, "a", encoding="utf-8") as f:
                f.write(log_entry + "\n")
        except Exception:
            pass

    def update_status(self, agent_state: dict):
        """Generates the status.json for the dashboard to read."""
        try:
            # We add a last_updated timestamp to let the dashboard know it's fresh
            dashboard_data = {
                "last_updated": datetime.now().isoformat(),
                "agent_state": agent_state
            }
            with open(STATUS_FILE, "w", encoding="utf-8") as f:
                json.dump(dashboard_data, f, ensure_ascii=False, indent=2)
        except Exception as e:
            self.log(f"Error writing status.json: {e}", "WARNING")
