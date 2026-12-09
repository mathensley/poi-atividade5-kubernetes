import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

"""Run on the LSD VM. Reset the group's workloads and apply one policy."""
APPS = ('cpu', 'memory', 'io')
SCENARIOS = ('baseline', 'hpa1', 'hpa2', 'vpa1', 'vpa2')

def k(*args, capture=False):
    print('+ kubectl', *args, file=sys.stderr, flush=True)
    return subprocess.run(['kubectl', *args], check=True, text=True, capture_output=capture, timeout=180).stdout

def obj(*args):
    return json.loads(k(*args, '-o', 'json', capture=True))

def reset_policies():
    for kind in ('hpa', 'vpa'):
        allowed = {f'{kind}-poi-{a}' for a in APPS}
        found = {o['metadata']['name'] for o in obj('get', kind, '-n', 'default')['items']}
        if found - allowed:
            raise RuntimeError(f'Unexpected autoscalers: {found - allowed}; refusing automatic reset')
        k('delete', kind, *sorted(allowed), '-n', 'default', '--ignore-not-found=true')

def reset_app(root, app):
    k('apply', '-n', 'default', '-f', str(root / 'k8s' / f'{app}.yaml'))
    k('scale', '-n', 'default', f'deployment/poi-{app}', '--replicas=1')

    for _ in range(2):
        k('rollout', 'restart', '-n', 'default', f'deployment/poi-{app}')
        k('rollout', 'status', '-n', 'default', f'deployment/poi-{app}', '--timeout=120s')
        desired = obj('get', 'deployment', f'poi-{app}', '-n', 'default')['spec']['template']['spec']['containers'][0]['resources']
        pods = obj('get', 'pods', '-n', 'default', '-l', f'app=poi-{app}')['items']
        active = [p for p in pods if not p['metadata'].get('deletionTimestamp') and p['status'].get('phase') == 'Running']
        if len(active) == 1 and active[0]['spec']['containers'][0]['resources'] == desired:
            return
        time.sleep(3)
    raise RuntimeError(f'Could not verify one Pod with original resources for {app}')

def reset_vpa_history():
    # No group's VPA may be active during this reset.
    for cp in obj('get', 'verticalpodautoscalercheckpoints', '-n', 'default')['items']:
        name = cp['metadata']['name']
        if cp.get('spec', {}).get('vpaObjectName') in {f'vpa-poi-{a}' for a in APPS} or name.startswith('vpa-poi-'):
            k('delete', 'verticalpodautoscalercheckpoint', name, '-n', 'default', '--ignore-not-found=true')
    
    for component in ('vpa-recommender', 'vpa-updater'):
        k('rollout', 'restart', '-n', 'kube-system', f'deployment/{component}')
    for component in ('vpa-recommender', 'vpa-updater'):
        k('rollout', 'status', '-n', 'kube-system', f'deployment/{component}', '--timeout=120s')

def main():
    p = argparse.ArgumentParser()
    p.add_argument('--root', required=True, type=Path)
    p.add_argument('--app', choices=APPS, required=True)
    p.add_argument('--scenario', choices=SCENARIOS, required=True)
    p.add_argument('--cleanup', action='store_true')
    args = p.parse_args()
    
    if k('config', 'current-context', capture=True).strip() != 'minikube':
        raise RuntimeError('Unexpected Kubernetes context')
    
    # Validate files before making changes.
    base = args.root / 'k8s' / f'{args.app}.yaml'
    if not base.is_file():
        raise FileNotFoundError(base)
    policy = None
    if args.scenario != 'baseline' and not args.cleanup:
        policy = args.root / 'autoscaling' / args.scenario[:3] / f'policy-{args.scenario[-1]}' / f'{args.app}.yaml'
        if not policy.is_file():
            raise FileNotFoundError(policy)
    reset_policies()

    # Restore the selected app's baseline before each run and after it.
    reset_app(args.root, args.app)
    if policy is not None:
        if args.scenario.startswith('vpa'):
            reset_vpa_history()
        k('apply', '-f', str(policy))
    k('get', 'deployments', '-n', 'default')
    k('get', 'hpa,vpa', '-n', 'default')

if __name__ == '__main__':
    main()