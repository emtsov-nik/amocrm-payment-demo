FROM python:3.12-slim
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app app
RUN useradd --create-home demo && chown demo /srv
USER demo
CMD ["uvicorn", "app.asgi:app", "--host", "0.0.0.0", "--port", "8010"]
