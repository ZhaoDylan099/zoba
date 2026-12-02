"""When the solver can place no stop, the organizer gets a reason they can act on."""

from app.api.itinerary import nothing_fits_reason
from app.services.routing import UNREACHABLE_MINUTES


def reason(**overrides) -> str:
    values = dict(city_name="Chicago", day_minutes=11 * 60, shortest_visit=30, nearest_travel=20)
    values.update(overrides)
    return nothing_fits_reason(**values)


def test_day_shorter_than_any_visit_points_at_daily_hours():
    text = reason(day_minutes=20, shortest_visit=30)

    assert "daily hours" in text
    assert "20 min" in text


def test_short_day_with_nearby_home_base_blames_the_hours_not_the_home_base():
    # A 30-minute day, places 3 minutes away, shortest visit 30 minutes.
    text = reason(day_minutes=30, shortest_visit=30, nearest_travel=3)

    assert "daily hours" in text
    assert "home base" not in text


def test_home_base_far_from_the_city_points_at_the_home_base():
    text = reason(nearest_travel=11 * 60)

    assert "home base" in text
    assert "11 h" in text
    assert "Chicago" in text


def test_unreachable_home_base_says_no_route():
    text = reason(nearest_travel=UNREACHABLE_MINUTES)

    assert "can be reached" in text
    assert "home base" in text


def test_otherwise_blames_opening_hours():
    assert "opening hours" in reason()
