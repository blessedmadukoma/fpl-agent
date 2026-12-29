"""The owner sees who used the page, without personal data."""

from fpl.visits import Visits


def test_each_team_has_one_row_with_the_newest_first(tmp_path):
    visits = Visits(tmp_path / "visits.sqlite")
    for entry_id, name, action in [(1, "First FC", "open"), (2, "Second FC", "open"), (2, "Second FC", "ask"),
                                   (2, "Second FC", "open")]:
        visits.add(entry_id, name, action)

    teams = {team.entry_id: (team.team_name, team.visits, team.questions) for team in Visits(tmp_path / "visits.sqlite").teams()}

    assert teams == {1: ("First FC", 1, 0), 2: ("Second FC", 2, 1)}
