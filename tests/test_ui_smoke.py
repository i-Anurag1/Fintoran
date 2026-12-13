import os
import pytest

st_testing = pytest.importorskip("streamlit.testing.v1")
AppTest = st_testing.AppTest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_app_renders_login_screen(temp_db):
    at = AppTest.from_file(os.path.join(ROOT, "app.py"), default_timeout=15)
    at.run()
    assert not at.exception


@pytest.mark.parametrize(
    "page_rel",
    [
        "pages/overview.py",
        "pages/transactions.py",
        "pages/analytics.py",
        "pages/budgets.py",
        "pages/insights.py",
        "pages/market.py",
        "pages/settings.py",
    ],
)
def test_authenticated_pages_render_without_exception(temp_db, sample_user, page_rel):
    temp_db.insert_transactions(
        sample_user["id"],
        [
            {"date": "2026-09-01", "description": "Salary", "amount": 50000, "type": "credit", "category": "Income", "is_recurring": 1, "is_anomaly": 0},
            {"date": "2026-09-02", "description": "Swiggy", "amount": -500, "type": "debit", "category": "Food & Dining", "is_recurring": 0, "is_anomaly": 0},
        ],
    )
    at = AppTest.from_file(os.path.join(ROOT, page_rel), default_timeout=15)
    at.session_state["user"] = sample_user
    at.session_state["current_balance"] = 25000.0
    at.run()
    assert not at.exception


def test_transactions_page_empty_filter_does_not_crash(temp_db, sample_user):
    temp_db.insert_transactions(
        sample_user["id"],
        [
            {"date": "2026-09-02", "description": "Swiggy", "amount": -500, "type": "debit", "category": "Food & Dining", "is_recurring": 0, "is_anomaly": 0},
        ],
    )
    at = AppTest.from_file(os.path.join(ROOT, "pages/transactions.py"), default_timeout=15)
    at.session_state["user"] = sample_user
    at.run()
    at.text_input[0].set_value("NO_SUCH_MERCHANT_XYZ").run()
    assert not at.exception
