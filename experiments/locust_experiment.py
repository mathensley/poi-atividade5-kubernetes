import csv
import json
import os
import time
from pathlib import Path

from locust import HttpUser, LoadTestShape, constant_pacing, events, task

APP = os.environ.get('APP', 'cpu')
HOSTS = {'cpu': 'http://150.165.85.77:8025', 'memory': 'http://150.165.85.77:8125', 'io': 'http://150.165.85.77:8225'}
ENDPOINTS = {'cpu': '/cpu?n=100000', 'memory': '/memory?mb=50&hold_ms=1000', 'io': '/io?mb=20'}
USERS = {'cpu': (1, 3, 8), 'memory': (1, 4, 10), 'io': (1, 3, 8)}
LOW, MEDIUM, HIGH = USERS[APP]
PACING = float(os.getenv('PACING', '3'))
SMOKE = os.getenv('SMOKE', '0') == '1'
DURATIONS = [10, 10, 15, 10, 10] if SMOKE else [90, 90, 180, 60, 60]
STAGES = []
end = 0
for name, duration, users in zip(('low', 'medium', 'high', 'low_return', 'recovery'), DURATIONS, (LOW, MEDIUM, HIGH, LOW, 0)):
    STAGES.append({'name': name, 'start_s': end, 'end_s': end + duration, 'users': users})
    end += duration

out = Path(os.getenv('RUN_DIR', 'results/manual'))
start_epoch = None
request_file = None
writer = None

class ApplicationUser(HttpUser):
    host = HOSTS[APP]
    wait_time = constant_pacing(PACING)

    @task
    def execute_request(self):
        # Leave HTTP 0 unchanged so Locust preserves the transport exception.
        with self.client.get(ENDPOINTS[APP], name=APP, timeout=10,
                             allow_redirects=False, catch_response=True) as response:
            if response.status_code not in (0, 200):
                response.failure(f'HTTP {response.status_code}')

class ExperimentShape(LoadTestShape):
    def tick(self):
        elapsed = self.get_run_time()
        for stage in STAGES:
            if elapsed < stage['end_s']:
                return stage['users'], 2
        return None

@events.test_start.add_listener
def on_start(environment, **kwargs):
    global start_epoch, request_file, writer
    out.mkdir(parents=True, exist_ok=True)
    start_epoch = time.time()
    meta = {'app': APP, 'start_epoch': start_epoch, 'pacing_s': PACING,
            'smoke': SMOKE, 'stages': STAGES}
    (out / 'load_profile.json').write_text(json.dumps(meta, indent=2), encoding='utf-8')
    request_file = (out / 'requests.csv').open('w', newline='', encoding='utf-8')
    writer = csv.DictWriter(request_file, fieldnames=['start_epoch','end_epoch','elapsed_s','stage','latency_ms','status','success','error'])
    writer.writeheader()
    request_file.flush()

@events.request.add_listener
def on_request(request_type, name, response_time, response_length,
               exception, response=None, start_time=None, **kwargs):
    if writer is None or start_epoch is None:
        return
    finish = time.time()
    begin = float(start_time) if start_time is not None else finish - response_time / 1000
    elapsed = max(0, begin - start_epoch)
    stage = next((s['name'] for s in STAGES if elapsed < s['end_s']), 'after_test')
    status = getattr(response, 'status_code', 0) or 0
    writer.writerow({'start_epoch': begin, 'end_epoch': finish, 'elapsed_s': elapsed,
                     'stage': stage, 'latency_ms': response_time, 'status': status,
                     'success': int(exception is None and status == 200),
                     'error': '' if exception is None else str(exception)})
    request_file.flush()

@events.test_stop.add_listener
def on_stop(environment, **kwargs):
    global request_file, writer
    if request_file is not None:
        request_file.close()
        request_file = None
        writer = None
    (out / 'load_finished.json').write_text(json.dumps({'end_epoch': time.time()}), encoding='utf-8')