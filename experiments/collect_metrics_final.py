import argparse
import json
import subprocess
import time
from datetime import datetime, timezone

COMMANDS = {
    'pod_metrics': ['get', '--raw', '/apis/metrics.k8s.io/v1beta1/namespaces/default/pods'],
    'node_metrics': ['get', '--raw', '/apis/metrics.k8s.io/v1beta1/nodes'],
    'pods': ['get', 'pods', '-n', 'default', '-o', 'json'],
    'deployments': ['get', 'deployments', '-n', 'default', '-o', 'json'],
    'hpa': ['get', 'hpa', '-n', 'default', '-o', 'json'],
    'vpa': ['get', 'vpa', '-n', 'default', '-o', 'json'],
    'events': ['get', 'events', '-n', 'default', '-o', 'json'],
}

def main():
    p = argparse.ArgumentParser()
    p.add_argument('--duration', type=int, required=True)
    p.add_argument('--interval', type=int, default=15)
    args = p.parse_args()
    start = time.monotonic()
    
    while time.monotonic() - start < args.duration:
        tick = time.monotonic()
        sample = {'timestamp': datetime.now(timezone.utc).isoformat(), 'epoch': time.time(), 'errors': {}}
        for name, command in COMMANDS.items():
            try:
                result = subprocess.run(['kubectl', *command], text=True, capture_output=True, check=True, timeout=8)
                sample[name] = json.loads(result.stdout)
            except Exception as exc:
                sample[name] = None
                sample['errors'][name] = str(exc)
        print(json.dumps(sample, separators=(',', ':')), flush=True)
        remaining = args.duration - (time.monotonic() - start)
        if remaining <= 0:
            break
        time.sleep(max(0, min(args.interval - (time.monotonic() - tick), remaining)))

if __name__ == '__main__':
    main()