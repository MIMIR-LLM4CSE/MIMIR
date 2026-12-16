/** The clusters as the drawer draws them (`mimir.cluster/1`), and the runs placed on them. */
import { describe, expect, it } from "vitest";
import { placeRuns, stateSections } from ".";
import type { PanelGroup, PanelSection, WatchedRun } from "../types";

// Ten nodes of one kind: two idle, six full, one half used, one drained.
const ROOM = { nodes: 9, out: 1, idle: 2, cpus: 576, cpus_free: 160, gpus: 36, gpus_free: 10 };

const kind = (over: Record<string, unknown> = {}) => ({
  id: "host:hpc1/kind:aa", arch: "x86_64", cpus: 64, mem_mb: 515000, gres: "gpu:a100:4",
  sockets: 2, cores_per_socket: 32, threads_per_core: 1, features: "avx512,ib",
  gpus: [{ model: "a100", count: 4 }], partitions: ["gpu"], nodes: ["gpu001", "gpu002"],
  nodes_total: 10, room: ROOM, profile: null,
  actions: [{ id: "probe", ask: "Probe one node of the '4× a100' kind on scheduler 'hpc1', partition 'gpu'." }],
  ...over,
});

const scheduler = (over: Record<string, unknown> = {}) => ({
  name: "hpc1", ssh: "hpc1", local: false, private_jobs: false, degraded: null,
  left_out: { nodes: 3, partitions: { admin: "root only" } },
  load: { read_at: "2026-10-13T09:41:00Z", queue_read: true, room: ROOM,
          partitions: [{ name: "gpu", room: ROOM, waiting: 3 }] },
  kinds: [kind()],
  actions: [{ id: "forget", tool: "cluster_schedulers", args: { forget: "hpc1" } }],
  ...over,
});

const cluster = (data: Record<string, unknown>): PanelSection | undefined =>
  stateSections([{ uri: "mimir://cluster", name: "cluster", schema: "mimir.cluster/1",
                   data: { schema: "mimir.cluster/1", jobs: null, schedulers: [], ...data } }])[0];

const host = (over: Record<string, unknown> = {}) => cluster({ schedulers: [scheduler(over)] })!.groups![0];
const kindRow = (over: Record<string, unknown> = {}) => host(over).groups![0].groups![0];
const values = (g: PanelGroup) => Object.fromEntries((g.lines ?? []).map((l) => [l.label, l.value]));

describe("the Cluster section", () => {
  it("is not there on a host that reaches no scheduler and has no queue", () => {
    expect(cluster({})).toBeUndefined();
  });

  it("says the user's own jobs, most first", () => {
    const section = cluster({ jobs: { by_state: { RUNNING: 1, PENDING: 2 }, running: 1 } })!;
    expect(section.lines).toEqual([{ label: "your jobs", value: "2 pending, 1 running", state: "running" }]);
    expect(cluster({ jobs: { by_state: {}, running: 0 } })!.lines[0].value).toBe("none queued");
  });

  it("lays a scheduler's partitions out as a table, with the room on its row", () => {
    const row = host();
    expect(row.id).toBe("host:hpc1");
    expect(row.value).toBe("160 CPUs · 10 GPUs free");
    expect(row.table).toEqual({
      columns: ["Partition", "Idle nodes", "Free CPUs", "Free GPUs", "Waiting"],
      rows: [["gpu", "2 / 9", "160", "10", "3"]],
    });
    expect(row.detail).toContain("Over ssh to hpc1 · read at 09:41 UTC");
    expect(row.detail).toContain("all users");
  });

  it("fills a bar per partition in service with its busy nodes, a full one marked", () => {
    const full = { ...ROOM, idle: 0, cpus_free: 0, gpus_free: 0 };
    const down = { ...ROOM, nodes: 0, idle: 0 };
    const row = host({ load: { ...scheduler().load, partitions: [
      { name: "gpu", room: ROOM, waiting: 3 },
      { name: "big", room: full, waiting: 0 },
      { name: "old", room: down, waiting: 0 },
    ] } });
    expect(row.meters).toEqual([
      { label: "gpu", used: 7, total: 9, caption: "2 / 9 idle · 160 CPUs · 10 GPUs free · 3 waiting" },
      { label: "big", used: 9, total: 9, caption: "0 / 9 idle · full", state: "warn" },
    ]);
  });

  it("says what it leaves out, and why", () => {
    expect(values(host()).hidden).toBe(
      "3 nodes outside your partitions (admin: root only) · 1 node down, drained or reserved");
  });

  it("says an unread queue is unknown, not zero", () => {
    const row = host({ load: { ...scheduler().load, queue_read: false,
                               partitions: [{ name: "gpu", room: ROOM, waiting: null }] } });
    expect(row.table!.rows[0][4]).toBe("?");
    expect(row.detail).toContain("The queue did not answer");
  });

  it("says the queue is only the user's on a site that hides the others'", () => {
    const row = host({ private_jobs: true });
    const waiting = row.lines!.find((l) => l.label === "waiting")!;
    expect(waiting.state).toBe("warn");
    expect(waiting.value).toContain("PrivateData=jobs");
    expect(row.detail).toContain("your jobs queued");
    expect(host().lines!.some((l) => l.label === "waiting")).toBe(false);
  });

  it("keeps the hardware when the node listing did not answer", () => {
    const row = host({ load: null, hardware: "x86_64 · a100", kinds: [kind({ room: null })] });
    expect(row.value).toBe("x86_64 · a100");
    expect(row.table).toBeUndefined();
    expect(row.lines!.find((l) => l.label === "free")!.state).toBe("warn");
    expect(row.groups![0].groups![0].value).toBeUndefined();
  });

  it("leaves out a kind with no node in service, and counts it", () => {
    const down = { ...ROOM, nodes: 0, idle: 0, out: 2, cpus_free: 0, gpus_free: 0, gpus: 0 };
    const row = host({ kinds: [kind({ room: down })], load: { ...scheduler().load, room: down } });
    expect(row.groups).toBeUndefined();
    expect(row.value).toBe("out of service");
    expect(values(row).hidden).toContain("2 nodes down");
  });

  it("offers to forget a remote cluster, never the local one", () => {
    expect(host().call).toMatchObject({ label: "Forget this cluster", tool: "cluster_schedulers",
                                        args: { forget: "hpc1" } });
    expect(host().call!.confirm).toContain("node profiles");
    expect(host({ local: true, ssh: null, actions: [] }).call).toBeUndefined();
  });
});

describe("a kind of machine", () => {
  it("sits under a heading of its own", () => {
    const [heading] = host().groups!;
    expect(heading).toMatchObject({ id: "host:hpc1/kinds", label: "Machine types", value: "1 kind" });
  });

  it("is named by what it is and lists its specs", () => {
    const row = kindRow();
    expect(row.id).toBe("host:hpc1/kind:aa");
    expect(row.label).toBe("gpu — 4× a100 · 64 CPUs · 503 GB");
    expect(row.nodes).toEqual(["gpu001", "gpu002"]);
    expect(values(row)).toMatchObject({
      nodes: "gpu001, gpu002 +8", cpu: "x86_64 · 2 × 32 cores", partitions: "gpu",
      "gpu memory": "unknown until a node is profiled", features: "avx512,ib",
    });
  });

  it("says what is free on it now", () => {
    expect(kindRow().value).toBe("2 / 9 idle");
    expect(values(kindRow()).free).toBe("2 / 9 nodes · 160 CPUs · 10 GPUs · 1 down");
  });

  it("names the first two of many partitions", () => {
    expect(kindRow({ kinds: [kind({ partitions: ["gpu", "cpu", "a", "b"] })] }).label)
      .toMatch(/^gpu, cpu \+2 — /);
  });

  it("offers the probe its server worded when it is not profiled", () => {
    const row = kindRow();
    expect(row.action).toEqual({ kind: "probe", label: "Profile a node",
                                 prompt: expect.stringContaining("'hpc1'") });
    expect(row.state).toBeUndefined();
  });

  it("carries what only a probed node could say", () => {
    const profile = { node: "gpu001", probed_at: "2026-10-02", partial: false, partial_reason: "",
                      cpu_model: "AMD EPYC 7763", simd: ["avx2", "avx512f"], march: "znver3",
                      os: { id: "rhel", version: "8.10", glibc: "2.28" },
                      gpu_memory: "81920 MiB", compute_cap: "8.0" };
    const row = kindRow({ kinds: [kind({ profile, actions: [] })] });
    expect(values(row)).toMatchObject({
      "cpu model": "AMD EPYC 7763", "vector isa": "avx2, avx512f", "-march=native": "znver3",
      os: "rhel 8.10 · glibc 2.28", "compute capability": "8.0", "gpu memory": "80 GB per GPU",
    });
    expect(row.detail).toBe("Profiled on gpu001, 2026-10-02");
    expect(row.action).toBeUndefined();
  });
});

describe("the runs on the machines", () => {
  const sections = (): PanelSection[] => [{
    section: "Cluster", title: "Cluster", lines: [], groups: [
      { id: "host:local", label: "local", host: "local", local: true,
        groups: [{ id: "host:local/kind:aa", label: "64 cpus", nodes: ["cpu001"] }] },
      { id: "host:hpc1", label: "hpc1", host: "hpc1", local: false,
        groups: [{ id: "host:hpc1/kinds", label: "Machine types",
                   groups: [{ id: "host:hpc1/kind:bb", label: "4× a100", nodes: ["gpu001", "gpu007"] }] }] },
    ],
  }];
  const hosts = (out: PanelSection[]) => out[0].groups!;

  it("puts a shell run on this machine: it names no scheduler", () => {
    const run = { job_key: "k1", state: "running", pid: 4242, command: "make -j64" } as WatchedRun;
    const { sections: out, unplaced } = placeRuns(sections(), [run]);
    expect(hosts(out)[0].badges!.map((b) => b.pid)).toEqual([4242]);
    expect(hosts(out)[1].badges).toBeUndefined();
    expect(unplaced).toEqual([]);
  });

  it("puts a cluster run on its host and on its node's kind, under the heading", () => {
    const run = { job_key: "j1", state: "running", scheduler: "hpc1", node: "gpu007" } as unknown as WatchedRun;
    const out = placeRuns(sections(), [run]).sections;
    const hpc1 = hosts(out)[1];
    expect(hpc1.badges!.map((b) => b.job_key)).toEqual(["j1"]);
    expect(hpc1.groups![0].badges).toBeUndefined();
    expect(hpc1.groups![0].groups![0].badges![0].nodes).toEqual(["gpu007"]);
  });

  it("keeps a run on a node outside the sample on its host", () => {
    const run = { job_key: "j9", state: "running", scheduler: "hpc1", nodes: ["gpu042"] } as WatchedRun;
    const hpc1 = hosts(placeRuns(sections(), [run]).sections)[1];
    expect(hpc1.badges!.map((b) => b.job_key)).toEqual(["j9"]);
    expect(hpc1.groups![0].groups![0].badges).toBeUndefined();
  });

  it("shows a run on an unknown scheduler apart rather than not at all", () => {
    const run = { job_key: "j7", state: "running", scheduler: "hpc9" } as WatchedRun;
    const { sections: out, unplaced } = placeRuns(sections(), [run]);
    expect(hosts(out).every((g) => !g.badges)).toBe(true);
    expect(unplaced.map((r) => r.job_key)).toEqual(["j7"]);
  });

  it("leaves the sections it was given as they were", () => {
    const given = sections();
    placeRuns(given, [{ job_key: "k1", state: "running" } as WatchedRun]);
    expect(given[0].groups![0].badges).toBeUndefined();
  });
});
