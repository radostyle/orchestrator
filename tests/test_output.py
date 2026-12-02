from orch.output import docs_ready, missing_outputs


def test_missing_outputs_names_each_gap(tmp_path):
    (tmp_path / "shortener.py").write_text("def shorten(url):\n    return url\n")
    (tmp_path / "test_shortener.py").write_text("def test_shorten():\n    assert True\n")
    assert missing_outputs(tmp_path) == ["missing api schema", "missing integration test"]


def test_docs_need_a_markdown_file():
    assert not docs_ready({"documents": ["setup.md"]})
    assert docs_ready({"files": [{"path": "setup.md", "content": "# Setup\n"}]})
