#!/usr/bin/env python3
"""Run a configured, persona-based mock interview in the terminal using typed answers.

Start the local API first. This script signs in through the development demo endpoint, so the
backend must have AUTH_DEMO_ENABLED=true. Model routing is still controlled by models.toml.
"""

import argparse
import errno
import http.cookiejar
import json
import os
import sys
import time
import urllib.error
import urllib.request
import uuid

PERSONA_ORDER = ("recruiter", "hiring_manager", "technical", "leadership")


class BackendUnavailable(RuntimeError):
    pass


class InterviewClient:
    def __init__(self, base_url: str, origin: str):
        self.base_url = base_url.rstrip("/")
        self.origin = origin.rstrip("/")
        self.csrf_token = ""
        self.cookies = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.cookies))

    def request(self, method: str, path: str, payload: dict | None = None):
        headers = {"Accept": "application/json", "Origin": self.origin}
        data = None
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if method not in {"GET", "HEAD"} and self.csrf_token and path != "/api/auth/demo":
            headers["X-CSRF-Token"] = self.csrf_token
        request = urllib.request.Request(f"{self.base_url}{path}", data=data, headers=headers, method=method)
        try:
            with self.opener.open(request, timeout=240) as response:
                raw = response.read()
        except urllib.error.HTTPError as error:
            raw = error.read()
            try:
                detail = json.loads(raw).get("detail", raw.decode("utf-8", errors="replace"))
            except (json.JSONDecodeError, AttributeError):
                detail = raw.decode("utf-8", errors="replace")
            raise RuntimeError(f"HTTP {error.code}: {detail}") from None
        except urllib.error.URLError as error:
            if isinstance(error.reason, OSError) and error.reason.errno == errno.ECONNREFUSED:
                raise BackendUnavailable(f"No backend is listening at {self.base_url}") from None
            raise BackendUnavailable(f"Could not connect to backend at {self.base_url}: {error.reason}") from None
        except TimeoutError as error:
            raise RuntimeError(f"Request to {self.base_url} timed out: {error}") from None
        return json.loads(raw) if raw else {}

    def login_demo(self):
        self.request("POST", "/api/auth/demo", {})
        self.csrf_token = self.request("GET", "/api/auth/me")["csrf_token"]


def prompt(label: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    value = input(f"{label}{suffix}: ").strip()
    return value or default


def prompt_multiline(label: str, required: bool = False) -> str:
    print(f"{label} (finish by entering a single '.' on its own line; blank to skip):")
    lines = []
    while True:
        line = input()
        if line == ".":
            break
        lines.append(line)
    value = "\n".join(lines).strip()
    if required and not value:
        raise ValueError(f"{label} cannot be empty")
    return value


def choose_persona(client: InterviewClient) -> str:
    available = {item["id"]: item for item in client.request("GET", "/api/personas")}
    choices = [available[key] for key in PERSONA_ORDER if key in available]
    print("\nChoose the interview persona:")
    for index, item in enumerate(choices, 1):
        print(f"  {index}. {item['name']} — {item['round']}")
        print(f"     {item['description']}")
    while True:
        value = input("Persona number [2]: ").strip() or "2"
        if value.isdigit() and 1 <= int(value) <= len(choices):
            return choices[int(value) - 1]["id"]
        print("Choose one of the listed numbers.")


def choose_resume(client: InterviewClient) -> str | None:
    resumes = client.request("GET", "/api/resumes")
    if not resumes:
        print("No saved resumes found; continuing without one.")
        return None
    print("\nSaved resumes:")
    print("  0. No resume")
    for index, resume in enumerate(resumes, 1):
        print(f"  {index}. {resume['name']} ({resume['filename']})")
    while True:
        value = input("Resume number [0]: ").strip() or "0"
        if value.isdigit() and 0 <= int(value) <= len(resumes):
            return resumes[int(value) - 1]["id"] if int(value) else None
        print("Choose one of the listed numbers.")


def collect_configuration(client: InterviewClient) -> dict:
    print("\nConfigure your mock interview. Enter '.' on a line by itself to finish longer text fields.")
    persona = choose_persona(client)
    job_title = prompt("Role / job title", "Software Engineer")
    company = prompt("Company (optional)")
    while True:
        years = prompt("Years of experience", "3")
        if years.isdigit() and 0 <= int(years) <= 50:
            break
        print("Enter a whole number from 0 to 50.")
    while True:
        duration = prompt("Interview duration in minutes (5–60)", "30")
        if duration.isdigit() and 5 <= int(duration) <= 60:
            break
        print("Enter a whole number from 5 to 60.")
    job_description = prompt_multiline("Job description", required=False)
    custom_instructions = prompt_multiline("Extra interviewer guidance", required=False)
    resume_id = choose_resume(client)
    company_url = prompt("Company or job URL (optional)")
    return {
        # The standard role-focused session supports typed turns through /turn-text; it remains
        # timed and uses the selected persona. "text" is reserved for untimed topic practice.
        "mode": "voice",
        "job_title": job_title,
        "company": company,
        "experience_years": int(years),
        "job_description": job_description,
        "custom_instructions": custom_instructions,
        "duration_minutes": int(duration),
        "persona": persona,
        "resume_id": resume_id,
        "company_url": company_url,
    }


def collect_answer() -> str:
    print("\nYour answer (enter a blank line to submit; :finish ends and requests feedback; :quit abandons):")
    lines = []
    while True:
        line = input()
        if not line:
            break
        lines.append(line)
    return "\n".join(lines).strip()


def finish_and_show_report(client: InterviewClient, interview_id: str):
    interview = client.request("POST", f"/api/interviews/{interview_id}/finish", {})
    print("\nBuilding your evidence-based feedback…")
    for _ in range(120):
        if interview.get("status") in {"finished", "report_failed"}:
            break
        time.sleep(2)
        interview = client.request("GET", f"/api/interviews/{interview_id}")
    if interview.get("status") != "finished":
        print(f"Report status: {interview.get('status', 'unknown')}")
        print(f"Open this interview in the web app to retry or inspect it: {interview_id}")
        return
    print(f"\nPractice score: {interview.get('score')}/100")
    print("Rubric weights are provisional; this is practice feedback, not a hiring prediction.")
    report = interview.get("report") or {}
    print(json.dumps(report, ensure_ascii=False, indent=2))


def run_interview(client: InterviewClient, configuration: dict):
    interview = client.request("POST", "/api/interviews", configuration)
    interview_id = interview["id"]
    profile = interview.get("persona_profile", {})
    print(f"\nCreated {profile.get('name', configuration['persona'])} interview for {configuration['job_title']}.")
    print(f"Interview ID: {interview_id}")
    joined = client.request("POST", f"/api/interviews/{interview_id}/join", {})
    version = joined["version"]
    question = joined.get("current_question")
    print(f"\n{profile.get('name', 'Interviewer')}: {question}")
    while question:
        answer = collect_answer()
        if answer == ":quit":
            client.request("POST", f"/api/interviews/{interview_id}/abandon", {})
            print("Interview abandoned.")
            return
        if answer == ":finish":
            finish_and_show_report(client, interview_id)
            return
        if not answer:
            print("Please enter an answer, :finish, or :quit.")
            continue
        result = client.request(
            "POST",
            f"/api/interviews/{interview_id}/turn-text",
            {"text": answer, "version": version, "request_id": str(uuid.uuid4())},
        )
        version = result["version"]
        question = result["reply"]
        print(f"\n{profile.get('name', 'Interviewer')}: {question}")
        if result["done"]:
            break
        remaining = result.get("remaining_seconds")
        if remaining is not None:
            print(f"[{remaining // 60} minutes remaining]")
    finish_and_show_report(client, interview_id)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--base-url",
        default=os.getenv("SURI_API_URL", "http://127.0.0.1:8000"),
        help="Local backend URL (default: %(default)s)",
    )
    parser.add_argument(
        "--origin",
        default=os.getenv("FRONTEND_ORIGIN", "http://localhost:3000"),
        help="Allowed browser origin configured on the backend (default: %(default)s)",
    )
    args = parser.parse_args()
    client = InterviewClient(args.base_url, args.origin)
    try:
        client.login_demo()
        configuration = collect_configuration(client)
        run_interview(client, configuration)
    except BackendUnavailable as error:
        print(f"\n{error}", file=sys.stderr)
        print(
            "Start the local API in another terminal first (see RUN.md, 'Run a persona interview in terminal text mode').",
            file=sys.stderr,
        )
        print(
            "For a temporary local database, run the documented Alembic upgrade, then start uvicorn on port 8000.",
            file=sys.stderr,
        )
        return 1
    except (RuntimeError, ValueError) as error:
        print(f"\nError: {error}", file=sys.stderr)
        if "HTTP 404" in str(error) or "HTTP 401" in str(error):
            print("This runner needs a development backend with AUTH_DEMO_ENABLED=true.", file=sys.stderr)
        return 1
    except (EOFError, KeyboardInterrupt):
        print("\nStopped.")
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
