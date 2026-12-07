"""Inline assets for the owner page: stylesheet, script and icon sprite.

They are Python strings, not files, so they ship in every install without package-data
rules, and the page serves them inline under the existing CSP (the script by its hash).
"""
