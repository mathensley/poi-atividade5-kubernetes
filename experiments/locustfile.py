import os

from locust import HttpUser, task, constant_pacing
from dotenv import load_dotenv

load_dotenv()

ENDPOINTS = {
    "cpu": "/cpu?n=100000",
    "memory": "/memory?mb=50&hold_ms=1000",
    "io": "/io?mb=20",
}

HOSTS = {
    "cpu": "http://150.165.85.77:8025",
    "memory": "http://150.165.85.77:8125",
    "io": "http://150.165.85.77:8225",
}

APP = os.getenv("APP", "cpu")

print(f"Running load test for {APP} app at {HOSTS[APP]}{ENDPOINTS[APP]}")


class ApplicationUser(HttpUser):

    host = HOSTS[APP]
    wait_time = constant_pacing(float(os.getenv("PACING", "3")))
    
    @task
    def execute_request(self):
        with self.client.get(ENDPOINTS[APP], name=APP, timeout=10, catch_response=True) as response:
            if response.status_code != 200:
                response.failure(f"HTTP {response.status_code}")