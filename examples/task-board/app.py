"""A small board that runs as a monolith or as web, API and queue worker."""

import os
import secrets
import sys
import time
from pathlib import Path
from typing import Literal

import psycopg
import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from psycopg.rows import dict_row
from pydantic import BaseModel, Field
from redis import Redis
from redis.exceptions import RedisError

app = FastAPI(docs_url=None, openapi_url=None, redoc_url=None)
cache = (
    Redis.from_url(os.environ["REDIS_URL"], socket_timeout=4, decode_responses=True)
    if os.getenv("REDIS_URL")
    else None
)
db = os.getenv("DATABASE_URL")
seed = [
    ("Sketch the onboarding flow", "Design", 0),
    ("Add keyboard shortcuts", "Feature", 0),
    ("Write release notes", "Content", 0),
    ("Test the mobile layout", "Design", 1),
    ("Connect the activity feed", "Feature", 1),
    ("Audit contrast in dark mode", "Design", 2),
    ("Test the public preview link", "Platform", 2),
]


class Task(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    label: Literal["Design", "Feature", "Content", "Platform"] = "Feature"


class Move(BaseModel):
    lane: int = Field(ge=0, le=2)


def connect():
    return psycopg.connect(db, connect_timeout=2, row_factory=dict_row)


def migrate():
    with connect() as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS tasks (
          id SERIAL PRIMARY KEY, title text NOT NULL, label text NOT NULL, lane int NOT NULL)""")
        conn.execute("CREATE TABLE IF NOT EXISTS versions (version integer PRIMARY KEY)")
        if conn.execute(
            "INSERT INTO versions VALUES (1) ON CONFLICT DO NOTHING RETURNING version"
        ).fetchone():
            with conn.cursor() as cur:
                cur.executemany("INSERT INTO tasks(title,label,lane) VALUES (%s,%s,%s)", seed)


def worker():
    while True:
        try:
            task = cache.blpop("jobs", timeout=2)
            if task:
                _, value = task
                ident, counts = value.split(":", 1)
                done, total = map(int, counts.split("/"))
                cache.setex(
                    "result:" + ident, 30, f"{done} of {total} complete · {total - done} remaining"
                )
        except (RedisError, ValueError):
            time.sleep(1)


def submit(done, total):
    ident = secrets.token_hex(10)
    cache.rpush("jobs", f"{ident}:{done}/{total}")
    for _ in range(20):
        result = cache.getdel("result:" + ident)
        if result:
            return result
        time.sleep(0.05)
    raise HTTPException(503, "Worker unavailable")


@app.get("/ready")
def ready():
    if db:
        with connect() as conn:
            conn.execute("SELECT id FROM tasks LIMIT 1")
    if cache is not None:
        submit(0, 0)
    return {"ready": True}


@app.get("/")
def home():
    return FileResponse(Path(__file__).with_name("index.html"))


if db:

    @app.get("/api/tasks")
    def tasks():
        with connect() as conn:
            return {
                "tasks": conn.execute("SELECT * FROM tasks ORDER BY id").fetchall(),
                "pr": os.getenv("PREVIEW_PR"),
                "sha": os.getenv("PREVIEW_SHA", "")[:8],
                "worker": cache is not None,
            }

    @app.post("/api/tasks", status_code=201)
    def create(task: Task):
        if not task.title.strip():
            raise HTTPException(422, "Enter a title")
        with connect() as conn:
            return conn.execute(
                "INSERT INTO tasks(title,label,lane) VALUES(%s,%s,0) RETURNING *",
                (task.title.strip(), task.label),
            ).fetchone()

    @app.patch("/api/tasks/{number}")
    def move(number: int, change: Move):
        with connect() as conn:
            row = conn.execute(
                "UPDATE tasks SET lane=%s WHERE id=%s RETURNING *", (change.lane, number)
            ).fetchone()
            if not row:
                raise HTTPException(404, "Task missing")
            return row

    @app.delete("/api/tasks/{number}")
    def delete(number: int):
        with connect() as conn:
            return {"removed": conn.execute("DELETE FROM tasks WHERE id=%s", (number,)).rowcount}

    @app.post("/api/report")
    def report():
        if cache is None:
            raise HTTPException(404, "Worker disabled")
        rows = tasks()["tasks"]
        return {"message": submit(sum(r["lane"] == 2 for r in rows), len(rows))}


if __name__ == "__main__":
    action = sys.argv[1] if len(sys.argv) > 1 else "serve"
    if action == "worker":
        worker()
    elif action == "migrate":
        migrate()
    else:
        uvicorn.run(app, host="0.0.0.0", port=int(os.getenv("PORT", "8080")), access_log=False)
