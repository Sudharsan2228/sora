from sora.conversation.service import concise_spoken_text


def test_concise_spoken_text_returns_first_sentence_only() -> None:
    display = (
        "The window is ready. The workspace also contains three files, but I can open "
        "the folder and explain every directory if you ask."
    )
    assert concise_spoken_text(display) == "The window is ready."


def test_concise_spoken_text_bounds_long_first_sentence() -> None:
    display = "This is a deliberately long first sentence containing many more than fifteen words about the project and the exact files that were found."
    spoken = concise_spoken_text(display)
    assert len(spoken.split()) <= 15
    assert spoken.endswith(".")


def test_concise_spoken_text_hides_technical_fragments() -> None:
    assert concise_spoken_text("Approval id apr_123 expires at 18:30; task id tsk_42") == "Approval needed."
    assert concise_spoken_text("Process id 4928 http://127.0.0.1:8000") == "Action unavailable."


def test_concise_spoken_text_handles_empty() -> None:
    assert concise_spoken_text("") == ""
