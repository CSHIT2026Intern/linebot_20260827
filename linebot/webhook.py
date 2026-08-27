# simple LINE webhook receiver for capturing userId
# Run on your machine, expose with ngrok, then point LINE webhook to https://<your-ngrok>/callback

from flask import Flask, request
import json
from pathlib import Path

OUT_DIR = Path(__file__).parent
LAST_EVENT = OUT_DIR / "last_event.json"
USER_ID_FILE = OUT_DIR / "line_userid.txt"

app = Flask(__name__)

@app.route("/callback", methods=["GET", "POST"])
def callback():
    # Accept GET (healthcheck) and POST (LINE webhook)
    if request.method == "GET":
        print("/callback GET received - returning 200")
        return "OK", 200

    ev = request.get_json(silent=True)
    print("/callback POST received")
    # save full event for inspection
    try:
        with LAST_EVENT.open("w", encoding="utf-8") as f:
            json.dump(ev, f, ensure_ascii=False, indent=2)
        print(f"Wrote last_event.json ({LAST_EVENT})")
    except Exception as ex:
        print("Failed writing last_event.json:", ex)

    # extract userId from any event and write the last seen one
    try:
        events = ev.get("events", []) if isinstance(ev, dict) else []
        for e in events:
            src = e.get("source", {})
            uid = src.get("userId")
            if uid:
                try:
                    with USER_ID_FILE.open("w", encoding="utf-8") as f:
                        f.write(uid)
                    print(f"Wrote userId to {USER_ID_FILE}: {uid}")
                except Exception as ex:
                    print("Failed writing userId:", ex)
    except Exception as ex:
        print("Error processing events:", ex)

    # Always return 200 so LINE considers webhook delivered
    return "OK", 200

if __name__ == "__main__":
    # debug server on port 5000 (changed per request)
    app.run(host="0.0.0.0", port=5000)
