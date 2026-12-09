"""Run Locust on Windows; use SSH only for cluster administration and metrics."""
import argparse
import csv
import json
import os
import shlex
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
APPS = ('cpu', 'memory', 'io')
SCENARIOS = ('baseline', 'hpa1', 'hpa2', 'vpa1', 'vpa2')
PORTS = {'cpu': 8025, 'memory': 8125, 'io': 8225}

def main():
    p = argparse.ArgumentParser()
    p.add_argument('--identity', type=Path)
    p.add_argument('--host', default='ubuntu@150.165.85.77')
    p.add_argument('--port', type=int, default=2225)
    p.add_argument('--remote-root', default='/home/ubuntu/poi-atividade5-grupo25')
    p.add_argument('--apps', nargs='+', choices=APPS, default=list(APPS))
    p.add_argument('--scenarios', nargs='+', choices=SCENARIOS, default=list(SCENARIOS))
    p.add_argument('--smoke', action='store_true', help='Short validation; results kept separately')
    p.add_argument('--resume', action='store_true', help='Skip only scenarios with completed.json')
    args = p.parse_args()
    ssh = ['ssh', '-p', str(args.port), '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10', '-o', 'ServerAliveInterval=15', '-o', 'ServerAliveCountMax=4']
    scp = ['scp', '-P', str(args.port), '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10']
    if args.identity:
        ssh += ['-i', str(args.identity), '-o', 'IdentitiesOnly=yes']
        scp += ['-i', str(args.identity), '-o', 'IdentitiesOnly=yes']
    ssh += [args.host]
    remote_exp = args.remote_root.rstrip('/') + '/experiments'
    def remote(*words):
        return ssh + [' '.join(shlex.quote(str(w)) for w in words)]
    def prepare(app, scenario, cleanup=False):
        cmd = remote('python3', remote_exp + '/prepare_scenario.py', '--root', args.remote_root, '--app', app, '--scenario', scenario, *(['--cleanup'] if cleanup else []))
        subprocess.run(cmd, check=True, timeout=300)
    def health(app):
        url = f'http://150.165.85.77:{PORTS[app]}/health'
        last = None
        for _ in range(12):
            try:
                with urllib.request.urlopen(url, timeout=5) as resp:
                    if resp.status == 200 and json.load(resp).get('status') == 'ok':
                        return
            except Exception as exc:
                last = exc
            time.sleep(2)
        raise RuntimeError(f'Health check failed: {app}: {last}')
    subprocess.run(remote('mkdir', '-p', remote_exp), check=True, timeout=30)
    for file in ('prepare_scenario.py', 'collect_metrics_final.py'):
        subprocess.run(scp + [str(HERE / file), f'{args.host}:{remote_exp}/{file}'], check=True, timeout=60)
    # Store clock offset estimate for later alignment of Kubernetes and client data.
    before = time.time()
    r = subprocess.run(remote('date', '+%s.%N'), capture_output=True, text=True, check=True, timeout=20)
    after = time.time()
    offset = float(r.stdout.strip()) - (before + after) / 2
    print(f'Estimated VM clock minus Windows: {offset:+.3f}s (round trip {after-before:.3f}s)', flush=True)
    root = HERE / 'results' / ('smoke' if args.smoke else 'final')
    root.mkdir(parents=True, exist_ok=True)
    duration = 55 if args.smoke else 480
    for app in args.apps:
        for scenario in args.scenarios:
            out = root / app / scenario
            if (out / 'completed.json').exists() and args.resume:
                print(f'Skipping completed {app}/{scenario}', flush=True)
                continue
            if out.exists() and any(out.iterdir()):
                # Keep the previous attempt; never mix metrics from distinct runs.
                out.rename(out.with_name(out.name + '_previous_' + str(time.time_ns())))
            out.mkdir(parents=True, exist_ok=True)
            print(f'\n=== {app} / {scenario} ===', flush=True)
            (out / 'run_info.json').write_text(json.dumps({'app': app, 'scenario': scenario, 'smoke': args.smoke, 'clock_offset_vm_minus_windows_s': offset, 'planned_duration_s': duration}, indent=2), encoding='utf-8')
            collector = None
            success = False
            try:
                prepare(app, scenario)
                health(app)
                with (out / 'kubernetes.jsonl').open('w', encoding='utf-8') as stdout, (out / 'collector.log').open('w', encoding='utf-8') as stderr:
                    collector = subprocess.Popen(remote('python3', '-u', remote_exp + '/collect_metrics_final.py', '--duration', duration+25, '--interval', 15), stdout=stdout, stderr=stderr)
                    # Start collecting before generating requests.
                    for _ in range(20):
                        if collector.poll() is not None:
                            raise RuntimeError('Collector exited before load test')
                        if (out / 'kubernetes.jsonl').stat().st_size:
                            break
                        time.sleep(1)
                    else:
                        raise RuntimeError('No initial Kubernetes sample')
                    env = dict(os.environ, APP=app, PACING='3', SMOKE='1' if args.smoke else '0', RUN_DIR=str(out))
                    cmd = [sys.executable, '-m', 'locust', '-f', str(HERE/'locust_experiment.py'), '--headless', '--stop-timeout', '12', '--csv', str(out/'locust'), '--csv-full-history', '--exit-code-on-error', '0']
                    # HTTP failures are data, not infrastructure failures.
                    with (out/'locust.log').open('w', encoding='utf-8') as log:
                        subprocess.run(cmd, env=env, stdout=log, stderr=subprocess.STDOUT, check=True, timeout=duration+60)
                    if not (out/'load_finished.json').is_file():
                        raise RuntimeError('Locust did not finish normally')
                    if not (out/'requests.csv').is_file():
                        raise RuntimeError('Missing request CSV')
                    with (out/'requests.csv').open(encoding='utf-8', newline='') as f:
                        rows = list(csv.DictReader(f))
                    if not rows:
                        raise RuntimeError('No requests recorded')
                    collector.wait(timeout=90)
                    if collector.returncode != 0:
                        raise RuntimeError(f'Collector failed with exit code {collector.returncode}')
                    with (out/'kubernetes.jsonl').open(encoding='utf-8') as f:
                        samples = [json.loads(line) for line in f if line.strip()]
                    valid = sum(s.get('pod_metrics') is not None and s.get('pods') is not None for s in samples)
                    if valid < (2 if args.smoke else 10):
                        raise RuntimeError(f'Insufficient valid Kubernetes samples: {valid}')
                    success = True
            finally:
                if collector is not None and collector.poll() is None:
                    collector.terminate()
                    try:
                        collector.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        collector.kill()
                # Deactivate policies and restore original resources even after a failed run.
                prepare(app, scenario, cleanup=True)
            if success:
                (out/'completed.json').write_text(json.dumps({'completed_epoch': time.time(), 'requests': len(rows), 'failures': sum(r['success'] != '1' for r in rows), 'samples': len(samples), 'valid_samples': valid}, indent=2), encoding='utf-8')
                print(f'Completed {app}/{scenario}: {len(rows)} requests, {sum(r["success"] != "1" for r in rows)} failures, {valid} valid samples', flush=True)

if __name__ == '__main__':
    main()
