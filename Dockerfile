# Dataset job: downloads the benchmarks, scans them and writes the cleaned dataset to S3.
FROM public.ecr.aws/docker/library/python:3.12-slim

COPY infra/install_tools.sh /tmp/
RUN bash /tmp/install_tools.sh trivy && pip install --no-cache-dir checkov==3.2.510

RUN useradd --system --create-home app
COPY src/iacrepair /app/iacrepair
RUN chmod -R a+rX /app
ENV PYTHONPATH=/app PYTHONUNBUFFERED=1 LOG_LEVEL=ERROR
WORKDIR /home/app
USER app
CMD ["python", "-m", "iacrepair.dataset"]
