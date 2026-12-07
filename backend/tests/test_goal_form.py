from app.coach.goal_form import check_limit, plan_end, plan_start, save_block_reason


def test_plan_dates():
    assert plan_start() == "2027-01-01" and plan_end() == "2027-12-31"


def test_limit_boundaries():
    assert check_limit("x" * 449, "description").state == "ok"
    assert check_limit("x" * 450, "description").state == "near"
    assert check_limit("x" * 500, "description").state == "near"
    assert check_limit("x" * 501, "description").state == "over"
    assert check_limit("x" * 899, "measure").state == "ok"
    assert check_limit("x" * 1001, "measure").state == "over"


def test_block_reasons_have_exact_text():
    assert save_block_reason("  ", "") == "Add a Goal Description to save this draft."
    assert save_block_reason("x" * 503, "") == "Shorten the Goal Description by 3 characters. Career Runway accepts up to 500."
    assert save_block_reason("ok", "x" * 1001) == "Shorten the Measure of Success by 1 character. Career Runway accepts up to 1000."
    assert save_block_reason("ok", "") is None


def test_date_reasons_match_the_ui():
    from app.coach.goal_form import date_block_reason

    assert date_block_reason("2027-01-01", "2027-12-31") is None
    assert date_block_reason("", "") is None
    assert date_block_reason("2027-07-01", "2027-06-30") == "Start Date must be on or before Due Date."
    assert date_block_reason("1900-01-01", "") == "Start Date must fall between 2026 and 2029."
    assert date_block_reason("", "9999-12-31") == "Due Date must fall between 2026 and 2029."
    assert date_block_reason("20270101", "") == "Start Date must be a date (YYYY-MM-DD)."
    assert date_block_reason("2027-02-30", "") == "Start Date must be a date (YYYY-MM-DD)."
    # Year range before calendar, as in the TS mirror, so year 0 gives the same reason.
    assert date_block_reason("0000-01-01", "") == "Start Date must fall between 2026 and 2029."
    assert date_block_reason("0000-02-30", "") == "Start Date must fall between 2026 and 2029."
