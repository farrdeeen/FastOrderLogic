"""
services/calling/
─────────────────
The Calling module. Self-contained: nothing outside this package and
`routes/calling.py` knows it exists, apart from one `include_router` line in
main.py and one page id in access_control.py.

See ARCHITECTURE.md in this directory for the map of what it reuses and why.
"""
