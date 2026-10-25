"""Load profile: the people who use the application, doing what they do, with think time.

Personas and their share of users: care managers 50 %, representatives 30 %, patients 10 %,
administrators 10 %. Each signs in once (real sign-in, production hashing cost) and then works
with 2-6 seconds between actions; every user also polls the attention counts, as the web app does
every minute. Request names are route templates, so statistics group by endpoint, never by id.

The load rises in steps (StepShape) to find where latency and errors break; run it through
run_load.py, which also samples the database and the application's own metrics.
"""

import json
import random
from pathlib import Path

from locust import HttpUser, LoadTestShape, between, task

CREDS = json.loads((Path(__file__).parent / ".tmp" / "credentials.json").read_text())
DOMAIN = "nba.demo"
STEPS = [(10, 60), (25, 60), (50, 60), (100, 60), (200, 60), (300, 60)]  # (users, seconds)


class _Signed(HttpUser):
    abstract = True
    wait_time = between(2, 6)
    username = ""

    def account(self) -> tuple[str, str]:
        if self.username == "admin":
            return CREDS["admin_email"], CREDS["admin_password"]
        return f"{self.username}@{DOMAIN}", CREDS["demo_password"]

    def on_start(self) -> None:
        self.client.get("/api/health", name="/api/health")
        self.csrf = self.client.cookies.get("nba_csrf", "")
        email, password = self.account()
        with self.client.post(
            "/api/auth/login",
            json={"email": email, "password": password},
            headers={"X-CSRF-Token": self.csrf, "Origin": CREDS["base_url"]},
            name="/api/auth/login",
            catch_response=True,
        ) as response:
            if response.status_code != 200:
                response.failure(f"login {response.status_code}")
                return
            pending = response.json()["user"].get("pending_consents") or []
        if pending:
            self.client.post(
                "/api/privacy/accept",
                json={"kinds": pending},
                headers={"X-CSRF-Token": self.csrf, "Origin": CREDS["base_url"]},
                name="/api/privacy/accept",
            )

    @task(2)
    def attention(self) -> None:
        self.client.get("/api/me/attention", name="/api/me/attention")


class CareManager(_Signed):
    weight = 5

    def on_start(self) -> None:
        self.username = f"cm{random.randint(1, 10):02d}"
        super().on_start()
        self.patients: list[str] = []

    @task(4)
    def queue(self) -> None:
        self.client.get("/api/nba?limit=50", name="/api/nba")

    @task(4)
    def patients_list(self) -> None:
        r = self.client.get("/api/patients?limit=100", name="/api/patients")
        if r.ok:
            self.patients = [p["patient_id"] for p in r.json()["items"]]

    @task(3)
    def patient_360(self) -> None:
        if self.patients:
            self.client.get(
                f"/api/patients/{random.choice(self.patients)}", name="/api/patients/{patient_id}"
            )

    @task(2)
    def care_requests(self) -> None:
        self.client.get("/api/care/requests", name="/api/care/requests")

    @task(1)
    def search(self) -> None:
        self.client.get("/api/patients?q=PAT_00&limit=100", name="/api/patients (search)")

    @task(1)
    def insights(self) -> None:
        self.client.get("/api/insights/care", name="/api/insights/care")


class Representative(_Signed):
    weight = 3

    def on_start(self) -> None:
        self.username = f"rep{random.randint(1, 20):02d}"
        super().on_start()
        self.hcps: list[str] = []

    @task(4)
    def queue(self) -> None:
        self.client.get("/api/nba?limit=50", name="/api/nba")

    @task(4)
    def hcp_list(self) -> None:
        r = self.client.get("/api/hcps?limit=100", name="/api/hcps")
        if r.ok:
            self.hcps = [h["hcp_id"] for h in r.json()["items"]]

    @task(3)
    def hcp_360(self) -> None:
        if self.hcps:
            self.client.get(f"/api/hcps/{random.choice(self.hcps)}", name="/api/hcps/{hcp_id}")

    @task(2)
    def hcp_work(self) -> None:
        self.client.get("/api/hcp-work", name="/api/hcp-work")


class Patient(_Signed):
    weight = 1

    def on_start(self) -> None:
        self.username = f"pat{random.randint(1, 6):05d}"
        super().on_start()

    @task(3)
    def health(self) -> None:
        self.client.get("/api/me/health", name="/api/me/health")

    @task(2)
    def inbox(self) -> None:
        self.client.get("/api/me/inbox", name="/api/me/inbox")


class Administrator(_Signed):
    weight = 1
    username = "admin"

    @task(3)
    def overview(self) -> None:
        self.client.get("/api/analytics/overview", name="/api/analytics/overview")

    @task(2)
    def patients(self) -> None:
        self.client.get("/api/patients?limit=100", name="/api/patients")

    @task(2)
    def audit(self) -> None:
        self.client.get("/api/audit?limit=100", name="/api/audit")

    @task(1)
    def users(self) -> None:
        self.client.get("/api/admin/users?limit=100", name="/api/admin/users")


class StepShape(LoadTestShape):
    """10 → 25 → 50 → 100 → 200 → 300 users, one minute each, ramped at up to 10 users/s."""

    def tick(self):
        elapsed = self.get_run_time()
        total = 0
        for users, seconds in STEPS:
            total += seconds
            if elapsed < total:
                return users, 10
        return None
