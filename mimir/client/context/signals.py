from __future__ import annotations


# What counts as source: an edit to one of these is recorded as produced work and owes
# a check. Every source language belongs here whatever this machine has installed: the
# check itself is performed in-process (guardrails.verification.builtin_check), so what a file owes
# does not depend on a binary being on PATH. Every spelling of a language belongs here
# too (`.f`, `.f90`, `.f03`, …): a missing one is a file never recorded as modified.
SOURCE_FILE_EXTENSIONS: tuple[str, ...] = (
    # Python
    ".py", ".pyi", ".pyx", ".pxd",
    # C / C++ (sources and headers)
    ".c", ".h", ".cc", ".cpp", ".cxx", ".c++", ".hh", ".hpp", ".hxx", ".h++", ".inl",
    # CUDA / HIP — first-class HPC source
    ".cu", ".cuh", ".hip",
    # Fortran, every spelling: fixed form, free form, and the preprocessed variants
    ".f", ".for", ".ftn", ".f77", ".f90", ".f95", ".f03", ".f08", ".f18",
    # JVM / .NET
    ".java", ".kt", ".kts", ".scala", ".groovy", ".cs",
    # JavaScript / TypeScript
    ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx",
    # Systems / general purpose
    ".go", ".rs", ".swift", ".zig", ".ml", ".hs",
    # Scripting
    ".sh", ".bash", ".zsh", ".ksh", ".pl", ".pm", ".rb", ".php", ".lua", ".tcl",
    # Scientific / array languages
    ".jl", ".r", ".m",
    # Hardware description
    ".v", ".sv", ".vhd", ".vhdl",
    # Structured data and configuration. Not code, but a broken `pyproject.toml` or a
    # malformed manifest breaks a project exactly as a broken module does, and these
    # are the extensions the built-in floor holds a *real parser* for — the check costs
    # nothing and cannot be wrong. Formats with no stdlib parser (YAML above all) are
    # deliberately absent: recording them would only add files the floor can say
    # nothing precise about.
    ".json", ".toml", ".ini", ".cfg",
    ".xml", ".xsd", ".xsl", ".xslt", ".plist",
)
