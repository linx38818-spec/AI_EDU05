ARG BASE_IMAGE=python:3.11-slim
FROM ${BASE_IMAGE}
LABEL org.aiedu05.sandbox="1"
COPY runner.py /opt/aiedu/runner.py
WORKDIR /tmp
USER 65532:65532
ENTRYPOINT ["/usr/local/bin/python", "-I", "-B", "-u", "/opt/aiedu/runner.py"]
