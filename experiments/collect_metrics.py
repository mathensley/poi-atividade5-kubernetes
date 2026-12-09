import argparse
import json
import subprocess
import time

from datetime import datetime, timezone
from pathlib import Path


def kubectl_json(*args):
    result = subprocess.run(
        ["kubectl", *args],
        capture_output=True,
        text=True,
        timeout=10,
        check=True,
    )
    return json.loads(result.stdout)


def collect():
    commands = {
        "pod_metrics": [
            "get", "--raw",
            "/apis/metrics.k8s.io/v1beta1/namespaces/default/pods"
        ],
        "node_metrics": [
            "get", "--raw",
            "/apis/metrics.k8s.io/v1beta1/nodes"
        ],
        "pods": [
            "get", "pods", "-n", "default", "-o", "json"
        ],
        "deployments": [
            "get", "deployments", "-n", "default", "-o", "json"
        ],
        "hpa": [
            "get", "hpa", "-n", "default", "-o", "json"
        ],
        "vpa": [
            "get", "vpa", "-n", "default", "-o", "json"
        ],
        "events": [
            "get", "events", "-n", "default", "-o", "json"
        ],
    }

    sample = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "epoch": time.time(),
        "errors": {},
    }

    for name, command in commands.items():
        try:
            sample[name] = kubectl_json(*command)
        except Exception as error:
            sample[name] = None
            sample["errors"][name] = str(error)

    return sample


def main():
    parser = argparse.ArgumentParser()

    parser.add_argument("--output", required=True)
    parser.add_argument("--interval", type=int, default=15)

    args = parser.parse_args()

    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)

    print(f"Coletando métricas a cada {args.interval}s")
    print(f"Arquivo: {output}")

    try:
        with output.open("w", encoding="utf-8") as file:
            while True:
                start = time.monotonic()
                sample = collect()

                file.write(json.dumps(sample) + "\n")
                file.flush()

                print(sample["timestamp"], flush=True)

                metrics = sample.get("pod_metrics") or {}

                for pod in metrics.get("items", []):
                    for container in pod["containers"]:
                        print(
                            pod["metadata"]["name"],
                            container["usage"]["cpu"],
                            container["usage"]["memory"],
                            flush=True,
                        )

                if sample["errors"]:
                    print("Erros:", sample["errors"], flush=True)

                elapsed = time.monotonic() - start
                time.sleep(max(0, args.interval - elapsed))

    except KeyboardInterrupt:
        print("\nColeta finalizada.")


if __name__ == "__main__":
    main()