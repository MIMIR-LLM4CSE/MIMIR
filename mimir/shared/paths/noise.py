"""The directories a walk of a project skips: version control, build trees, environments
and caches."""

NOISE_DIRS = frozenset({
    ".git", ".hg", ".svn", "__pycache__", ".pytest_cache", ".mypy_cache",
    ".ruff_cache", ".cache", ".tox", ".eggs", "node_modules",
    ".venv", "venv", "env", ".env",
    "dist", "build", "site-packages",
    ".mcp_backups", ".continue",
})
