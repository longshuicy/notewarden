"""Part 2: folder structure, filing, titles, undo, attachment safety."""

from __future__ import annotations

from notewarden.core import attachment_test, guard, organize, titles
from notewarden.core.apply import apply, reject
from notewarden.core.config import Config
from notewarden.core.proposals import Proposals, batches
from notewarden.core.state import State
from tests.test_safety import assert_no_secrets_in


def make_structure(fake_notes, fake_llm, keep=("Journal",)):
    folders, mapping = organize.plan(fake_notes.iter_notes(), fake_llm, list(keep))
    organize.save_structure(folders, list(keep), None, mapping)
    return organize.accept_structure()


def test_plan_prompt_has_no_secrets(fake_notes, fake_llm, nw_home):
    make_structure(fake_notes, fake_llm)
    prompt = fake_llm.calls[-1]
    assert "ghp_Zq8w" not in prompt and "Tr0ub4dor" not in prompt
    assert "Dec 1" not in prompt  # kept folder "Journal" is not sent
    assert_no_secrets_in(nw_home)


def test_structure_roundtrip(fake_notes, fake_llm):
    s = make_structure(fake_notes, fake_llm)
    assert s.accepted
    assert {"Home", "Home/Recipes", "Home/House", "Travel", "Work", "Work/Meetings"} <= set(s.folders)
    assert "Home" not in s.leafs() and "Travel" in s.leafs()
    assert s.is_kept("Journal")


def test_propose_apply_and_undo_moves(fake_notes, fake_llm):
    s = make_structure(fake_notes, fake_llm)
    state, props = State(), Proposals()
    guard.scan(fake_notes.iter_notes(), fake_llm, Config(), state, props)  # flags n3, n4 (+ n2)
    n = organize.propose_moves(fake_notes.iter_notes(), s, fake_llm, Config(), state, props)
    moves = {p.note_id: p.detail["to"] for p in props.pending("move")}
    assert n == len(moves)
    assert moves["n1"] == "Home/Recipes" and moves["n7"] == "Travel"
    assert "n6" in moves  # plumber -> Home/House
    assert "n5" not in moves  # already in Work/Meetings
    assert "n9" not in moves  # shared
    assert "n10" not in moves  # kept folder
    assert "n4" not in moves  # still holds a secret

    res = apply(props.pending("move"), fake_notes, Config(), state, props)
    assert res.done == len(moves)
    assert fake_notes.notes["n1"]["folder"] == "Home/Recipes"
    batch = batches()[0]["batch"]

    done, problems = organize.undo(batch, fake_notes, State())
    assert done == len(moves) and not problems
    assert fake_notes.notes["n1"]["folder"] == "Notes"
    assert fake_notes.notes["n7"]["folder"] == "Random"
    assert organize.undo(batch, fake_notes, State())[0] == 0  # can't undo twice


def test_rejected_suggestions_are_not_repeated(fake_notes, fake_llm):
    s = make_structure(fake_notes, fake_llm)
    state, props = State(), Proposals()
    organize.propose_moves(fake_notes.iter_notes(["n1"]), s, fake_llm, Config(), state, props)
    reject(props.pending("move"), state, props)
    assert organize.propose_moves(fake_notes.iter_notes(["n1"]), s, fake_llm, Config(), state, props) == 0


def test_low_confidence_goes_nowhere_or_review(fake_notes, fake_llm):
    folders, _ = organize.plan(fake_notes.iter_notes(), fake_llm, [])
    organize.save_structure(folders, [], "Review")
    s = organize.accept_structure()
    state, props = State(), Proposals()
    # n10 ("Dec 1 ... run") matches no keyword -> low confidence
    organize.propose_moves(fake_notes.iter_notes(["n10"]), s, fake_llm, Config(), state, props)
    assert not props.pending("move")
    organize.propose_moves(fake_notes.iter_notes(["n10"]), s, fake_llm, Config(low_confidence="review"), state, props)
    assert props.pending("move")[0].detail["to"] == "Review"


def test_titles_for_untitled_notes(fake_notes, fake_llm):
    state, props = State(), Proposals()
    assert titles.needs_title(fake_notes.get_note("n6"))  # "New Note"
    assert not titles.needs_title(fake_notes.get_note("n1"))
    made, skipped = titles.propose_titles(fake_notes.iter_notes(), fake_notes, fake_llm, Config(), state, props)
    p = next(p for p in props.pending("title") if p.note_id == "n6")
    assert p.detail["title"] == "Kitchen sink leak"
    assert skipped >= 1  # n11 starts with an image and the attachment test never ran

    apply([p], fake_notes, Config(), state, props)
    assert fake_notes.get_note("n6").title == "Kitchen sink leak"
    batch = batches()[0]["batch"]
    organize.undo(batch, fake_notes, State())
    assert fake_notes.get_note("n6").title == "New Note"


def test_title_undo_skips_if_user_changed_it(fake_notes, fake_llm):
    state, props = State(), Proposals()
    titles.propose_titles(fake_notes.iter_notes(["n6"]), fake_notes, fake_llm, Config(), state, props)
    apply(props.pending("title"), fake_notes, Config(), state, props)
    fake_notes.notes["n6"]["body"] = "<div>My own title</div>" + fake_notes.notes["n6"]["body"]
    done, problems = organize.undo(batches()[0]["batch"], fake_notes, State())
    assert done == 0 and problems


def test_attachment_test_with_fake_notes(fake_notes):
    out = attachment_test.run(fake_notes, ask=lambda q: True, wait=lambda q: None, say=lambda s: None)
    r = out["results"]
    assert all(r[t] == "pass" for t in attachment_test.AUTO_SAMPLES)
    assert all(r[t] == "untested" for t in attachment_test.MANUAL)
    created = [w for w in fake_notes.writes if w[0] == "create"]
    trashed = [w for w in fake_notes.writes if w[0] == "trash"]
    assert len(created) == len(trashed)  # test notes cleaned up


def test_attachment_test_detects_loss(fake_notes):
    real_set_body = fake_notes.set_body

    def lossy(note_id, html):  # simulate Notes dropping tables on rewrite
        return real_set_body(note_id, html.replace("<table>", "<div>").replace("</table>", "</div>"))

    fake_notes.set_body = lossy
    out = attachment_test.run(fake_notes, ask=lambda q: True, wait=lambda q: None, say=lambda s: None,
                              types=["table", "link"])
    assert out["results"] == {"table": "fail", "link": "pass"}


def test_attachment_test_formatting_rewrite_asks_instead_of_failing(fake_notes):
    real_set_body = fake_notes.set_body

    def restyled(note_id, html):  # Notes writes <u> as a styled span after a save; looks the same
        html = html.replace("<u>", '<span style="text-decoration: underline">').replace("</u>", "</span>")
        return real_set_body(note_id, html)

    fake_notes.set_body = restyled
    asked, said = [], []
    for answer, expected in ((True, "pass"), (False, "fail")):
        out = attachment_test.run(fake_notes, ask=lambda q, a=answer: asked.append(q) or a,
                                  wait=lambda q: None, say=said.append, types=["formatting"])
        assert out["results"] == {"formatting": expected}
    assert any("Formatting test" in q for q in asked)
    assert any("<u>" in s and "check it by eye" in s for s in said)


def test_attachment_test_compare_verdicts():
    S = attachment_test.Snapshot
    png = [("image", "a.png")]
    assert attachment_test.compare(S(png, "x"), S([], "x"))[0] == "fail"
    assert attachment_test.compare(S(png, "x"), S([("image", "b.png")], "x"))[0] == "look"
    assert attachment_test.compare(S([], "<div>a</div><div>b</div>"), S([], "<div>a</div>"))[0] == "fail"
    assert attachment_test.compare(S([], "<ul><li>a</li></ul>"), S([], "<div>a</div>"))[0] == "fail"
    assert attachment_test.compare(S([], "<b>a</b>"), S([], "<h1>T</h1><b>a</b>")) == ("ok", None)
    assert attachment_test.compare(S([], "<b>a</b>"), S([], "<h1>T</h1><strong>a</strong>"))[0] == "look"


def test_unsafe_types_block_rewrites(fake_notes):
    state = State()
    note = fake_notes.get_note("n11")
    assert "image" in titles.unsafe_types(note, fake_notes, state)
    state.attachment_test = {"results": {"image": "pass"}}
    assert titles.unsafe_types(note, fake_notes, state) == set()


# ---- your input: must-have folders, hints, examples from your own filing ----------


def test_parse_wanted():
    assert organize.parse_wanted("Projects/Apollo: client Acme, telemetry") == {
        "Projects/Apollo": "client Acme, telemetry"}
    assert organize.parse_wanted("Projects/Apollo, Projects/Web") == {"Projects/Apollo": "", "Projects/Web": ""}
    assert organize.parse_wanted(" Travel / ") == {"Travel": ""}
    assert organize.parse_wanted("A/B/C") == {"A/B": ""}  # 2 levels max


def test_plan_keeps_wanted_folders_and_tells_the_model(fake_notes, fake_llm):
    wanted = {"Projects/Apollo": "client Acme", "Home/Recipes": ""}
    folders, _ = organize.plan(fake_notes.iter_notes(), fake_llm, [], wanted)
    assert "Apollo" in folders["Projects"] and folders["Home"].count("Recipes") == 1
    assert "Projects/Apollo — client Acme" in fake_llm.calls[-1]


def test_hints_roundtrip_inline_and_top_level(fake_notes, fake_llm):
    folders, _ = organize.plan(fake_notes.iter_notes(), fake_llm, [], {"Projects/Apollo": ""})
    organize.save_structure(folders, [], None, hints={"Projects/Apollo": "client Acme", "Travel": "trips, flights"})
    text = organize.config.folders_path().read_text()
    assert "- Apollo: client Acme" in text and "Travel: trips, flights" in text
    # the user edits the file by hand: adds a hinted subfolder
    organize.config.folders_path().write_text(text.replace("  - Apollo: client Acme\n",
                                                           "  - Apollo: client Acme\n  - Web: new site, Figma\n"))
    s = organize.accept_structure()
    assert "Projects/Web" in s.folders
    assert s.hints == {"Projects/Apollo": "client Acme", "Projects/Web": "new site, Figma", "Travel": "trips, flights"}
    # adding a folder later (approved "new folder" suggestion) keeps the hints
    from notewarden.core.apply import add_folder_to_structure
    add_folder_to_structure("Projects/Kitchen")
    s = organize.load_structure()
    assert "Projects/Kitchen" in s.folders and s.hints["Projects/Apollo"] == "client Acme"


def test_classify_prompt_has_hints_and_examples_without_secrets(fake_notes, fake_llm, nw_home):
    s = make_structure(fake_notes, fake_llm)
    organize.save_structure({"Home": ["Recipes", "House"], "Travel": [], "Work": ["Meetings"], "Notes": []}, [],
                            None, hints={"Home/House": "repairs, plumber, utilities"}, accepted=True)
    s = organize.load_structure()
    metas = fake_notes.list_notes()
    examples = organize.folder_examples(metas, s)
    note = fake_notes.get_note("n1")
    organize.classify(note, s, fake_llm, examples)
    prompt = fake_llm.calls[-1]
    assert "- Home/House — repairs, plumber, utilities" in prompt
    assert "(e.g. " in prompt
    assert note.title not in prompt.split("NOTE (")[0]  # a note is never its own example
    for m in metas:  # every example title is redacted
        for _, t in examples.get(m.folder, []):
            assert "ghp_Zq8w" not in t and "Tr0ub4dor" not in t
    assert_no_secrets_in(nw_home)


def test_examples_follow_your_filing(fake_notes, fake_llm):
    organize.save_structure({"Home": ["Recipes"], "Travel": []}, [], None, accepted=True)
    s = organize.load_structure()
    before = organize.folder_examples(fake_notes.list_notes(), s)
    nid = next(m.id for m in fake_notes.list_notes() if m.folder != "Travel" and m.title and not m.locked)
    fake_notes.ensure_folder("Travel")
    fake_notes.move_note(nid, "Travel")
    after = organize.folder_examples(fake_notes.list_notes(), s)
    assert nid in [i for i, _ in after.get("Travel", [])]
    assert nid not in [i for i, _ in before.get("Travel", [])]


def test_ollama_context_window_fits_the_prompt(monkeypatch):
    from notewarden.core.ollama import MAX_CTX, MIN_CTX, Ollama, context_for

    assert context_for("short") == MIN_CTX
    big = "x" * 90_000  # about the size of the folder-plan prompt
    assert 90_000 // 3 < context_for(big) <= MAX_CTX
    assert context_for("x" * 10_000_000) == MAX_CTX

    sent = []

    def fake_post(path, payload):
        sent.append(dict(payload["options"]))
        return {"response": "not json" if len(sent) == 1 else '{"ok": true}'}

    llm = Ollama("m")
    monkeypatch.setattr(llm, "_post", fake_post)
    assert llm.json(big) == {"ok": True}
    assert sent[0]["num_ctx"] == sent[1]["num_ctx"] == context_for(big)  # kept on the retry too
    assert sent[1]["temperature"] == 0.3


def test_moves_go_in_groups_with_progress_and_saves(fake_notes, fake_llm, monkeypatch):
    from notewarden.core.proposals import Proposal

    fake_notes.ensure_folder("Travel")
    props, state = Proposals(), State()
    ids = [n for n in fake_notes.notes if not fake_notes.notes[n]["shared"]][:3]
    ps = [props.add(Proposal(kind="move", note_id=i, title=i, folder=fake_notes.notes[i]["folder"],
                             detail={"to": "Travel"})) for i in ids]
    ps.append(props.add(Proposal(kind="move", note_id="gone", title="gone", folder="Work",
                                 detail={"to": "Travel"})))
    monkeypatch.setattr(organize, "MOVE_CHUNK", 2)
    saves, seen = [], []
    real_save = props.save
    monkeypatch.setattr(props, "save", lambda: (saves.append(1), real_save()))
    res = apply(ps, fake_notes, Config(), state, props, progress=seen.append)
    assert res.done == 3 and fake_notes.calls == 2  # 4 notes, 2 per call
    assert seen == [2, 4] and len(saves) >= 2  # saved after each group
    assert all(fake_notes.notes[i]["folder"] == "Travel" for i in ids)
    assert ps[-1].status == "failed" and ps[-1].error  # one bad note doesn't stop the rest
    assert Proposals().pending("move") == []


def test_moves_fall_back_to_one_at_a_time(fake_notes, fake_llm, monkeypatch):
    from notewarden.core.models import NotesError
    from notewarden.core.proposals import Proposal

    fake_notes.ensure_folder("Travel")
    props, state = Proposals(), State()
    nid = next(n for n in fake_notes.notes if not fake_notes.notes[n]["shared"])
    p = props.add(Proposal(kind="move", note_id=nid, title=nid, folder=fake_notes.notes[nid]["folder"],
                           detail={"to": "Travel"}))

    def boom(moves):
        raise NotesError("Notes did not answer in time.")

    monkeypatch.setattr(fake_notes, "move_notes", boom)
    assert apply([p], fake_notes, Config(), state, props).done == 1
    assert fake_notes.notes[nid]["folder"] == "Travel"


def test_progress_counts_across_kinds_and_undo_goes_in_groups(fake_notes, fake_llm, monkeypatch):
    from notewarden.core.proposals import Proposal

    fake_notes.ensure_folder("Travel")
    props, state = Proposals(), State()
    ids = [n for n in fake_notes.notes if not fake_notes.notes[n]["shared"]][:3]
    homes = {i: fake_notes.notes[i]["folder"] for i in ids}
    moves = [props.add(Proposal(kind="move", note_id=i, title=i, folder=homes[i], detail={"to": "Travel"}))
             for i in ids]
    done_marks = [props.add(Proposal(kind="manual_title", note_id=ids[0], title="t", folder=homes[ids[0]],
                                     detail={"title": "x"}))]
    seen = []
    res = apply(moves + done_marks, fake_notes, Config(), state, props, progress=seen.append)
    assert seen[-1] == 3 and seen == sorted(seen)

    monkeypatch.setattr(organize, "MOVE_CHUNK", 2)
    fake_notes.calls = 0
    ticks = []
    n, problems = organize.undo(res.batches[0], fake_notes, state, progress=ticks.append)
    assert n == 3 and not problems and fake_notes.calls == 2 and ticks == [2, 3]
    assert all(fake_notes.notes[i]["folder"] == homes[i] for i in ids)


def test_plan_reading_shows_progress_and_keeps_samples_small(fake_notes, fake_llm):
    big = "<div>Trip to Rome</div><img src='data:image/png;base64," + "A" * 200_000 + "'>"
    fake_notes.user_edit("n1", big, fake_notes.notes["n1"]["modified"])
    ticks = []
    samples, counts = organize.build_samples(fake_notes.iter_notes(), [], progress=ticks.append)
    assert ticks and ticks == list(range(1, len(ticks) + 1)) and sum(counts.values()) <= len(ticks)
    assert "AAAA" not in samples and len(samples) < 20_000


def test_titles_apply_shows_progress(fake_notes, fake_llm):
    from notewarden.core import titles
    from notewarden.core.proposals import Proposal

    props, state = Proposals(), State()
    nid = next(n for n in fake_notes.notes if not fake_notes.notes[n]["shared"]
               and not fake_notes.notes[n]["locked"])
    p = props.add(Proposal(kind="title", note_id=nid, title="", folder=fake_notes.notes[nid]["folder"],
                           detail={"title": "A title"}))
    seen = []
    titles.apply_titles([p], fake_notes, state, props, progress=seen.append)
    assert seen == [1]


def test_busy_spinner_reports_time(capsys):
    from notewarden.cli import ui

    with ui.busy("Thinking") as tick:
        tick()
    assert "Thinking done in" in capsys.readouterr().out
