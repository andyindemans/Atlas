# Atlas data migration -- one-off copy of the services' old SQLite files into
# PostgreSQL. Built with services/ as the context (see compose-services.yaml).
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY data-migration/requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# The modules that define each service's tables, every service's `app`
# package under its own name so the four do not collide.
COPY calendar/app/__init__.py calendar/app/database.py ./calendar_app/
COPY tasks/app/__init__.py tasks/app/database.py ./tasks_app/
COPY overview/app/__init__.py overview/app/config.py overview/app/database.py ./overview_app/
COPY planner/app/__init__.py planner/app/config.py planner/app/database.py ./planner_app/
COPY data-migration/migrate.py ./

ENTRYPOINT ["python", "migrate.py"]
