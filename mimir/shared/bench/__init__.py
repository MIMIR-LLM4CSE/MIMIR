"""The bench library: what a bench is (``config``), where its files live (``workspace``,
``store``), its code as content (``snapshots``), how it is built, run and measured
(``build``, ``proc_run``, ``region``, ``device_memory``), what a run's numbers mean
(``metrics``, ``numerics``, ``metric_catalog``, ``spec``, ``ceiling``) and the ratchet's
decisions (``ratchet``). No MCP: the servers and the runner import it; failures are
``errors.BenchError`` and answers are ``replies``'."""
