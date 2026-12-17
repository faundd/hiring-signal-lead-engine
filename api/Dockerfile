FROM python:3.12-slim
WORKDIR /srv
COPY api/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY api/app ./app
# Defaults baked into the image; docker-compose mounts the live folders on top,
# so editing a profile or the dashboard does not need a rebuild.
COPY profiles ./profiles
COPY web ./web
ENV PROFILES_DIR=/srv/profiles WEB_DIR=/srv/web
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
