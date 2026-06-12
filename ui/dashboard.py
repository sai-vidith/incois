from flask import Flask, render_template_string, jsonify, send_file
import os
import json

app = Flask(__name__)

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATUS_FILE = os.path.join(ROOT_DIR, "status.json")
REPAIR_STATE = os.path.join(ROOT_DIR, "repair_state.json")
LOG_FILE = os.path.join(ROOT_DIR, "pipeline_log.txt")
DICTIONARIES_DIR = os.path.join(ROOT_DIR, "dictionaries")

HTML_TEMPLATE = """
<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>INCOIS Dictionary Pipeline</title>
    <style>
        body { font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif; background-color: #0d1117; color: #c9d1d9; margin: 0; padding: 20px; }
        .container { max-width: 1000px; margin: auto; }
        .header { display: flex; justify-content: space-between; align-items: center; border-bottom: 1px solid #30363d; padding-bottom: 20px; margin-bottom: 20px; }
        h1 { margin: 0; color: #58a6ff; }
        .status-badge { padding: 5px 12px; border-radius: 20px; font-weight: bold; font-size: 0.9em; }
        .status-running { background-color: #238636; color: #ffffff; }
        .status-paused { background-color: #da3633; color: #ffffff; }
        .card { background-color: #161b22; border: 1px solid #30363d; border-radius: 6px; padding: 20px; margin-bottom: 20px; }
        .card-title { margin-top: 0; margin-bottom: 15px; color: #8b949e; font-size: 1.1em; }
        .progress-bar { width: 100%; background-color: #21262d; border-radius: 10px; overflow: hidden; margin-bottom: 10px; }
        .progress-fill { height: 10px; background-color: #58a6ff; transition: width 0.5s ease; }
        .grid { display: grid; grid-template-columns: 1fr; gap: 20px; }
        .log-container { background-color: #010409; border: 1px solid #30363d; border-radius: 6px; padding: 10px; font-family: monospace; font-size: 0.9em; max-height: 400px; overflow-y: auto; }
        .log-line { margin: 0; padding: 2px 0; border-bottom: 1px solid #21262d; }
        ul { padding-left: 20px; list-style-type: none; }
        li { margin-bottom: 15px; background: #21262d; padding: 10px; border-radius: 6px; }
        .btn-download { background-color: #238636; color: white; border: none; padding: 5px 15px; border-radius: 5px; cursor: pointer; float: right; font-weight: bold; text-decoration: none; font-size: 0.9em; }
        .btn-download:hover { background-color: #2ea043; }
    </style>
    <script>
        async function updateStatus() {
            try {
                const response = await fetch('/api/status');
                const data = await response.json();
                
                // Update Badge
                const state = data.agent_state;
                const badge = document.getElementById('main-status');
                if (state.paused) {
                    badge.className = 'status-badge status-paused';
                    badge.innerText = 'PAUSED: ' + (state.paused_reason || 'Unknown');
                } else {
                    badge.className = 'status-badge status-running';
                    badge.innerText = 'RUNNING';
                }
                
                // Update Orgs
                let orgHtml = '<ul>';
                for (const [org, info] of Object.entries(state.orgs)) {
                    let icon = info.phase === 'complete' ? '✅' : '🔄';
                    orgHtml += `<li>
                        <a href="/api/download/${org}" class="btn-download">Download Excel</a>
                        <b>${icon} ${org}</b>: ${info.phase} - ${info.terms} terms (Nulls: ${info.nulls})
                    </li>`;
                }
                orgHtml += '</ul>';
                document.getElementById('org-stats').innerHTML = orgHtml;
                
                // Update Logs
                const logResp = await fetch('/api/logs');
                const logs = await logResp.json();
                document.getElementById('logs').innerHTML = logs.map(l => `<p class="log-line">${l}</p>`).join('');
                document.getElementById('last-updated').innerText = "Last checked: " + new Date().toLocaleTimeString();
                
                // Fetch Repair Status
                try {
                    const repResp = await fetch('/api/repair_status');
                    if (repResp.ok) {
                        const repData = await repResp.json();
                        let repHtml = `<p><b>Status:</b> ${repData.status}</p>`;
                        if (repData.status !== "Offline/Not Started") {
                            repHtml += `
                                <p><b>Target:</b> ${repData.current_file}</p>
                                <p><b>Progress:</b> ${repData.progress}</p>
                                <p><span style="color: #da3633">🗑 Semantic Purged:</span> ${repData.words_deleted} words</p>
                                <p><span style="color: #238636">✨ DDG Repaired:</span> ${repData.nulls_repaired} definitions</p>
                            `;
                        }
                        document.getElementById('repair-stats').innerHTML = repHtml;
                    }
                } catch (e) {
                    console.error("Repair fetch error", e);
                }
                
            } catch (err) {
                console.error('Error fetching status', err);
            }
        }
        setInterval(updateStatus, 5000);
        window.onload = updateStatus;
    </script>
</head>
<body>
    <div class="container">
        <div class="header">
            <div>
                <h1>Autonomous Dictionary Pipeline</h1>
                <p id="last-updated" style="color: #8b949e; margin: 5px 0 0 0;">Last checked: ...</p>
            </div>
            <div id="main-status" class="status-badge status-running">LOADING...</div>
        </div>
        
        <div class="grid" style="grid-template-columns: 1fr 1fr;">
            <div class="card">
                <h3 class="card-title">Main Agent: Extract & Translate</h3>
                <div id="org-stats">Loading...</div>
            </div>
            
            <div class="card" style="border: 1px solid #d2a8ff;">
                <h3 class="card-title" style="color: #d2a8ff;">✨ DuckDuckGo Semantic Repair Daemon</h3>
                <div id="repair-stats">
                    <p style="color: #8b949e;font-style:italic;">Run 'python null_daemon.py' to start live repair sweeps.</p>
                </div>
            </div>
        </div>
        
        <div class="card">
            <h3 class="card-title">Live Pipeline Logs</h3>
            <div id="logs" class="log-container">Loading logs...</div>
        </div>
    </div>
</body>
</html>
"""

@app.route('/')
def index():
    return render_template_string(HTML_TEMPLATE)

@app.route('/api/status')
def api_status():
    if os.path.exists(STATUS_FILE):
        try:
            with open(STATUS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            return jsonify(data)
        except Exception:
            return jsonify({"agent_state": {"paused": True, "paused_reason": "Error mapping state", "orgs": {}}})
    return jsonify({"agent_state": {"paused": True, "paused_reason": "Agent not started yet", "orgs": {}}})

@app.route('/api/repair_status')
def api_repair_status():
    if os.path.exists(REPAIR_STATE):
        try:
            with open(REPAIR_STATE, "r", encoding="utf-8") as f:
                return jsonify(json.load(f))
        except Exception:
            pass
    return jsonify({"status": "Offline/Not Started", "current_file": "-", "progress": "-", "words_deleted": 0, "nulls_repaired": 0})

@app.route('/api/download/<org_name>')
def download_excel(org_name):
    # Security: limit org_name
    org_name = os.path.basename(org_name) 
    file_path = os.path.join(DICTIONARIES_DIR, f"{org_name}_Dictionary.xlsx")
    if os.path.exists(file_path):
        return send_file(file_path, as_attachment=True)
    return "File not found or not created yet. Wait for the agent to save the first batch.", 404

@app.route('/api/logs')
def api_logs():
    logs = []
    if os.path.exists(LOG_FILE):
        try:
            with open(LOG_FILE, "r", encoding="utf-8") as f:
                lines = f.readlines()
                # Return last 30 lines reversed
                logs = [line.strip() for line in lines[-30:]]
                logs.reverse()
        except:
            pass
    return jsonify(logs)

if __name__ == '__main__':
    port = int(os.getenv("DASHBOARD_PORT", 5050))
    # Listen on all interfaces so phone/tablet can connect
    app.run(host='0.0.0.0', port=port, debug=False)
