"""Role context: the cleaned job description (JD) for a person's role, stored by the refresh job and
read by the web process at session start. See docs/role-context/DESIGN.md for the interfaces.

Nothing under this package may import `app.jobs`, the Graph JD reader or the refresh code: the web
process imports this package, and the Graph credential belongs to the jobs only (LLD-04;
tests/test_role_context_credentials.py).
"""
