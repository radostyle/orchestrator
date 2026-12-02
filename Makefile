.PHONY: start live test

start:
	python3 -m pip install -e .
	python3 -m orch --agent fake dashboard

live:
	docker-compose up -d
	python3 -m pip install -e .
	python3 -m orch --agent openai --database-url postgresql://orch:orch@127.0.0.1:5432/orch dashboard

test:
	python3 -m pytest -q
