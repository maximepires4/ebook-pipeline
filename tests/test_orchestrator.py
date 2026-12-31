from unittest.mock import call, patch

import pytest

from epub_pipeline.pipeline.orchestrator import PipelineOrchestrator


@pytest.fixture
def orch():
    # Disable upload for test
    return PipelineOrchestrator(auto_save=True, enable_upload=False)


@patch("epub_pipeline.pipeline.orchestrator.EpubManager")
@patch("epub_pipeline.pipeline.orchestrator.find_book")
@patch("epub_pipeline.pipeline.orchestrator.shutil")
@patch("epub_pipeline.pipeline.orchestrator.tempfile")
@patch("epub_pipeline.pipeline.orchestrator.os")
@pytest.mark.parametrize(("saved", "status"), [(True, "processed"), (False, "failed")])
def test_process_file_flow(mock_os, mock_temp, mock_shutil, mock_find, mock_epub_cls, orch, saved, status):
    # Setup mocks
    mock_os.path.exists.return_value = True
    mock_os.path.basename.return_value = "book.epub"
    mock_os.path.dirname.return_value = "/tmp"

    # Mock join to return a simple string (MagicMocks as path components break things)
    def side_effect_join(*args):
        return "/".join(map(str, args))

    mock_os.path.join.side_effect = side_effect_join

    # Context manager for tempfile
    mock_temp.TemporaryDirectory.return_value.__enter__.return_value = "/tmp/tmpdir"

    # EpubManager setup
    manager = mock_epub_cls.return_value
    manager.get_curated_metadata.return_value = {
        "title": "Title",
        "authors": ["Author"],
        "isbn": "123",
        "date": "2023-01-01",
    }

    # Search setup: Found match!
    mock_find.return_value = ({"title": "New Title", "authors": ["New A"]}, 90, "ISBN")

    # Run
    # Patch KepubHandler to return True (success) and return a new path
    with patch(
        "epub_pipeline.pipeline.orchestrator.KepubHandler.convert_to_kepub",
        return_value=True,
    ):
        # Patch sanitize to be safe
        with patch(
            "epub_pipeline.pipeline.orchestrator.sanitize_filename",
            side_effect=lambda x: x.lower().replace(" ", "_"),
        ):
            with patch.object(orch.uploader, "process_file", return_value=saved):
                assert orch.process_file("/data/book.epub") == status

    # Assertions
    # 1. Metadata updated
    manager.update_metadata.assert_called()
    manager.save.assert_called()

    # 2. Renaming
    # Should be called. The filename changes from book.epub to title_author_2023.kepub.epub
    mock_shutil.move.assert_called()


def test_should_save_logic():
    orch = PipelineOrchestrator(auto_save=False)
    assert orch._should_save(90) is True
    with patch("builtins.input", return_value="y"):
        assert orch._should_save(30) is True
    with patch("builtins.input", return_value="n"):
        assert orch._should_save(30) is False


def test_interactive_review(orch):
    orch.interactive_fields = True
    local = {"title": "Old"}
    remote = {"title": "New", "authors": ["NewAuth"]}
    with patch("builtins.input", side_effect=["y", "y"]):
        approved = orch._review_metadata_changes(local, remote)
        assert approved["title"] == "New"
        assert approved["authors"] == ["NewAuth"]
    with patch("builtins.input", side_effect=["n", "n"]):
        approved = orch._review_metadata_changes(local, remote)
        assert approved is None


def test_process_directory(orch):
    with patch(
        "epub_pipeline.pipeline.orchestrator.os.listdir",
        return_value=["a.epub", "b.txt"],
    ):
        with patch("epub_pipeline.pipeline.orchestrator.os.path.exists", return_value=True):
            with patch.object(orch, "process_file") as mock_process:
                orch.process_directory("/data")
                mock_process.assert_called_once()


def test_directory_continues_after_failure(orch, tmp_path, capsys):
    files = ["first.epub", "broken.epub", "skip.epub", "last.EPUB"]
    results = ["processed", ValueError("invalid metadata"), "skipped", "processed"]
    with patch("os.listdir", return_value=files), patch.object(orch, "process_file", side_effect=results) as process:
        assert orch.process_directory(tmp_path) == 1

    assert process.call_args_list == [call(str(tmp_path / name)) for name in files]
    output = capsys.readouterr().out
    assert "broken.epub: invalid metadata" in output
    assert "2 processed, 1 failed, 1 skipped" in output


def test_directory_counts_copy_failure_and_missing_metadata(orch, tmp_path, capsys):
    (tmp_path / "empty.epub").touch()
    with patch("os.listdir", return_value=["gone.epub", "empty.epub"]), patch(
        "epub_pipeline.pipeline.orchestrator.EpubManager"
    ) as manager:
        manager.return_value.get_curated_metadata.return_value = None
        assert orch.process_directory(tmp_path) == 1

    output = capsys.readouterr().out
    assert "gone.epub" in output
    assert "0 processed, 1 failed, 1 skipped" in output


def test_directory_propagates_interrupt(orch, tmp_path):
    (tmp_path / "book.epub").touch()
    with patch.object(orch, "process_file", side_effect=KeyboardInterrupt), pytest.raises(KeyboardInterrupt):
        orch.process_directory(tmp_path)


def test_directory_counts_unreadable_book(orch, tmp_path, capsys):
    (tmp_path / "broken.epub").write_bytes(b"not a zip")
    assert orch.process_directory(tmp_path) == 1
    output = capsys.readouterr().out
    assert "broken.epub:" in output
    assert "0 processed, 1 failed, 0 skipped" in output
