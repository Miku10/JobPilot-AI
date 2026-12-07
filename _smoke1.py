import sys
sys.path.insert(0, r"C:\Users\27352\Documents\deepseek-harness\default-workspace\JobPilot_AI")
from jobpilot import config
config.ensure_dirs()
from jobpilot.db import database
database.init_db()
print("self_check:", database.self_check())
from jobpilot.services import source_registry, demo_seed
source_registry.seed_sources()
uid = demo_seed.seed_demo_user()
demo_seed.seed_demo_jobs()
print("demo user:", uid)
from jobpilot.main import app
print("fastapi app OK, routes:", len(app.routes))
