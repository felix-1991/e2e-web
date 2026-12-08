"""Replay postconditions for repeated semantic rows and scoped alerts."""

import pytest

from e2e_web.cache import delta, delta_evidenced, input_targets, matches_end, route


def observation(*lines, frames=()):
    return {"url": "https://app.example/form", "tree": "\n".join(lines), "frames": frames}


def end_recording(before, after):
    appeared, gone = delta(before, after)
    return {"appeared": appeared, "gone": gone, "end": route(after["url"])}


@pytest.mark.parametrize("start, end", [(1, 2), (2, 1), (1, 3), (3, 1)])
def test_replay_checks_the_change_in_counts(start, end):
    row = '- text "Item"'
    before, after = observation(*([row] * start)), observation(*([row] * end))
    trace = end_recording(before, after)
    assert matches_end(trace, before, after)
    assert not matches_end(trace, after, after)
    if abs(end - start) > 1:
        intermediate_count = (start + end) // 2
        assert not matches_end(trace, before, observation(*([row] * intermediate_count)))


@pytest.mark.parametrize("alert", ['- alert:', '- alert "Unexpected"', '- alertdialog "Unexpected"'])
def test_iframe_alerts_are_scoped_and_counted(alert):
    def frame(selector, *lines):
        return {"selector": selector, "tree": "\n".join(lines)}

    status = '- status "Saved"'
    before = observation(frames=[frame("iframe >> nth=0")])
    after = observation(frames=[frame("iframe >> nth=0", status)])
    new_alert = observation(frames=[frame("iframe >> nth=0", status, alert)])
    doubled = observation(frames=[frame("iframe >> nth=0", status, alert, alert)])
    other_frame = observation(frames=[frame("iframe >> nth=0", status, alert), frame("iframe >> nth=1", alert)])

    assert not matches_end(end_recording(before, after), before, new_alert)
    expected = end_recording(before, new_alert)
    assert matches_end(expected, before, new_alert)
    assert not matches_end(expected, before, doubled)
    assert not matches_end(expected, before, other_frame)


def test_selection_delta_is_bound_to_its_native_control():
    def view(first, second):
        def select(name, selected):
            return [f'- combobox "{name}":', *[
                f'  - option "{option}"' + (' [selected]' if selected == option else '')
                for option in ('A', 'B')]]
        return observation(*select('Source', first), *select('Destination', second))

    before, after = view('A', 'A'), view('B', 'A')
    entry = end_recording(before, after)
    assert matches_end(entry, before, after)
    assert not matches_end(entry, before, view('A', 'B'))


@pytest.mark.parametrize(("owner", "child", "state"), [
    ("listbox", "option", "selected"), ("radiogroup", "radio", "checked"),
    ("tablist", "tab", "selected"), ("menu", "menuitemcheckbox", "checked"),
    ("group", "checkbox", "checked"), ("form", "checkbox", "checked"),
])
def test_composite_state_delta_requires_the_same_owner(owner, child, state):
    def view(selected):
        rows = []
        for name in ("Source", "Destination"):
            rows.extend([f'- {owner} "{name}"', '  - group ""',
                         f'    - {child} "Default"' + (f' [{state}]' if name == selected else '')])
        return observation(*rows)

    before = view(None)
    trace = end_recording(before, view("Source"))
    assert matches_end(trace, before, view("Source"))
    assert not matches_end(trace, before, view("Destination"))


def test_truncated_end_cannot_prove_disappearance():
    before, after = observation('- button "Apply"'), observation()
    assert not matches_end(end_recording(before, after), before, dict(after, truncated=True))


def test_partial_select_options_cannot_prove_option_disappeared():
    before = observation('- combobox "Country":', '  - option "A"')
    after = observation('- combobox "Country":')
    entry = end_recording(before, after)
    partial = {"nodes": [{"options_truncated": True}]}
    assert not matches_end(entry, before, dict(after, **partial))
    assert not matches_end(entry, dict(before, **partial), after)


def test_passive_clock_delta_defers_to_stable_result_and_preserves_clock_only_evidence():
    start = observation('- text "12:30:10"')
    end = observation('- text "12:30:11"', '- status "Saved"')
    trace = end_recording(start, end)
    assert matches_end(trace, observation('- text "16:30:00"'), observation('- text "16:30:01"', '- status "Saved"'))
    assert not matches_end(trace, start, observation('- text "12:30:11"'))
    assert delta(start, observation('- text "12:30:11"')) == (['- text "12:30:11"'], ['- text "12:30:10"'])


def test_checkbox_delta_is_bound_to_table_row():
    def view(checked):
        rows = []
        for name in ('Alice', 'Bob'):
            rows.extend([f'- row "{name}"', '  - cell ""', '    - checkbox "Enable"' +
                         (' [checked]' if checked == name else '')])
        return observation(*rows)

    trace = end_recording(view(None), view('Alice'))
    assert not matches_end(trace, view(None), view('Bob'))


def test_nested_select_keeps_row_scope_and_its_echo_is_not_a_commit():
    def view(first, second):
        return observation(*(line for name, selected in [('Ada', first), ('Lin', second)] for line in (
            f'- row "{name}"', '  - combobox "Region":',
            '    - option "North"' + (' [selected]' if selected else ''),
        )))

    before, after = view(False, False), view(True, False)
    entry = end_recording(before, after)
    assert matches_end(entry, before, after)
    assert not matches_end(entry, before, view(False, True))
    assert not delta_evidenced(before, after, {('combobox', 'Region')}, recorded=entry)


def test_alert_in_a_named_card_is_bound_to_that_card():
    before = observation('- listitem "Plan A"', '- listitem "Plan B"')
    expected = observation('- listitem "Plan A"', '  - alert "Failed"', '- listitem "Plan B"')
    wrong = observation('- listitem "Plan A"', '- listitem "Plan B"', '  - alert "Failed"')
    assert not matches_end(end_recording(before, expected), before, wrong)


@pytest.mark.parametrize('count', ['全{}件です。', '{}件でした', '총 {}건입니다', '{}개예요', '{}건은 처리됩니다'])
def test_cjk_counts_do_not_crowd_out_a_stable_result(count):
    before = observation(f'- text "{count.format(41)}"')
    after = observation(f'- text "{count.format(42)}"', '- status "Saved"')
    assert delta(before, after)[0] == ['- status "Saved"']


@pytest.mark.parametrize('text', ['3行ですべて書く', '2行でしたためる', '2024 개도국 지원', '第 3 条'])
def test_cjk_phrases_on_a_new_route_are_kept(text):
    line = f'- text "{text}"'
    assert line in delta(observation(), observation(line, '- status "Ready"'), route_moved=True)[0]


@pytest.mark.parametrize('target', [
    dict(by='css', value='#email'), dict(by='label', value='Email'),
    dict(by='role', value='textbox', name='Email'), dict(by='role', value='textbox', name='Ema', exact=False),
])
def test_input_echo_requires_independent_evidence_even_if_one_anchor_side_was_omitted(target):
    old, new = '- textbox "Email": old@example.test', '- textbox "Email": new@example.test'
    before, after = observation(old), observation(new, '- status "Saved"')
    targets = input_targets([dict(op='fill', target=target)])
    assert not delta_evidenced(before, after, targets, recorded=dict(appeared=[new], gone=[]))
    assert delta_evidenced(before, after, targets, recorded=dict(appeared=['- status "Saved"'], gone=[]))
