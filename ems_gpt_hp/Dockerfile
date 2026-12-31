FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MALLOC_ARENA_MAX=2
RUN pip install --no-cache-dir numpy==2.3.5 PyMySQL==1.1.2 tzdata==2025.2
COPY *.py /app/ems_gpt_hp/
COPY icon.png /app/ems_gpt_hp/icon.png
COPY sql /app/ems_gpt_hp/sql/
COPY webui /app/ems_gpt_hp/webui/
COPY run.sh /run.sh
RUN chmod 0755 /run.sh
EXPOSE 8099
CMD ["/run.sh"]

