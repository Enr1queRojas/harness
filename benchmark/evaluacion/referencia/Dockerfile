FROM python:3.12-slim
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app app
COPY db db
COPY frontend frontend
ENV PYTHONPATH=/srv DB_PATH=/data/granero.db
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080"]
