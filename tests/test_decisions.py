"""A manager can look back at each decision."""

import sqlite3

from fpl.decisions import Decision, Decisions

FIRST, SECOND = Decision("No transfer", "Haaland", 60, "Safe"), Decision("Barry to Isak", "Isak", None, "")


def test_a_team_has_one_decision_for_each_gameweek(tmp_path):
    store = Decisions(tmp_path / "decisions.sqlite")
    store.save(1, 18, FIRST)
    store.save(1, 19, FIRST)
    store.save(1, 19, SECOND)
    store.save(2, 19, FIRST)

    assert Decisions(tmp_path / "decisions.sqlite").by_gameweek(1) == {18: FIRST, 19: SECOND}


def test_the_newest_decision_of_a_browser_moves_to_the_team(tmp_path):
    path = tmp_path / "decisions.sqlite"
    with sqlite3.connect(path) as con:
        con.execute("""create table decisions (browser text, entry_id integer, gw integer, plan text, captain text,
                       target integer, reason text, primary key (browser, entry_id, gw))""")
        con.execute("insert into decisions values ('z', 1, 19, 'No transfer', 'Haaland', 60, 'Safe')")
        con.execute("insert into decisions values ('a', 1, 19, 'Barry to Isak', 'Isak', null, '')")

    assert Decisions(path).by_gameweek(1) == {19: SECOND}
    Decisions(path).save(1, 19, FIRST)
    assert Decisions(path).by_gameweek(1) == {19: FIRST}
