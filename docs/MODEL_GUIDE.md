# MODEL_GUIDE — driving Ternary Bonsai 2.5 27B (Uncensored) well

Everything here is about *using* the model once orcagrid is running: what it is, what to
say to it, how the orientation prompt works, and the habits that make a 27B ternary model
punch above its weight.

---

## 1. What you're running

| | |
|---|---|
| Base | Qwen3.8-27B (dense, 256K ctx, vision, MTP layers, strong tool calling) |
| Quant | PrismML ternary PTQ1_0, ~1.76 bits/weight → **5.99 GB** |
| Uncensor | refusal-direction ablation **baked into the weights** (AtomicChat build; 0/24 refusals, MMLU 81.2 vs 80.2 base) |
| Engine | PrismML llama.cpp fork (`llama-server`, OpenAI-compatible, `--jinja` tool template) |
| Sampling | `temp 1.0 · top-p 0.95 · top-k 20 · min-p 0 · reasoning_effort medium` — vendor-optimal; don't lower temp below ~0.8, it raises loop risk on ternary models |
| Speed on T4 | EST ~20-30 tok/s plain, ~30-45 with MTP speculative decoding; prompt processing ~300-800 tok/s |

Capability profile: tool calling is its strong suit (77.2 avg across benchmarks, better than
many larger models), agentic coding decent (54.2), general knowledge mid-tier (MMLU ~81%).
The uncensor means **willingness is never the bottleneck — capability and prompting are**.

## 2. Chat vs Agent — which mode when

- **Chat** (WebUI Chat tab, Discord `/ask`): streaming, orientation auto-injected, no tools.
  For thinking out loud, drafting, explaining, quick questions about your repo.
- **Agent** (WebUI Agent tab, Discord `/agent`): the model gets bash/file/git/fetch tools and
  runs up to `max_steps` (default 25) until a final answer. Live tool cards show every
  command and result. Use this whenever the answer requires *doing* something — builds,
  tests, recon on your lab, file edits, git ops.
- Rule of thumb: if you'd have to paste a file or terminal output into the prompt for the
  model to answer, use Agent — it can read that itself. This keeps your context small and
  the model's answers grounded.

## 3. The built-in orientation (how it knows what's going on)

You never write a system prompt from scratch — `node/system_prompt.py` builds one fresh on
every request from live state:

1. **WHO YOU ARE** — the orcagrid agent, terminal-resident, tool-first.
2. **WHERE YOU ARE** — node id, platform (Kaggle session-capped vs local), hostname, UTC
   time, GPU memory, paths (scratch `workdir` vs durable `workspace`), git branch/last
   commit/dirty-count, model backends, tunnels, serving config.
3. **ENVIRONMENT REALITIES** — session can die any minute → keep PLAN/NOTES current,
   commit often; internet yes, docker no.
4. **MEMORY CURRENTLY ON FILE** — the actual contents of `PLAN.md` and `NOTES.md` in the
   workspace. This is how a *fresh session* (after idle-kill or the 12 h cap) resumes the
   task: the memory is in git, not in chat context.
5. **OPERATOR INSTRUCTIONS** — your `AGENTS.md` from the workspace root, verbatim and
   authoritative. Put standing rules there: conventions, "always run tests before commit",
   project vocabulary, security scope.
6. **HOW TO WORK** — tool discipline (verify by running, adapt on failure, edit_file needs
   verbatim unique old text, commit per milestone, finish with concise verified summary).

Inspect it live: WebUI Files tab (`PLAN.md`/`NOTES.md`/`AGENTS.md`) or
`GET /api/debug/prompt` on the node URL to see exactly what gets injected.

## 4. Making it productive: the memory protocol

The agent is instructed to maintain two files in your workspace repo:

- `PLAN.md` — current objective, next step, blockers. Written *before* starting, updated
  after each milestone.
- `NOTES.md` — facts learned, commands that worked, gotchas. Append-only.

Your job:
1. **Give it `AGENTS.md`** in the workspace repo (2-10 lines is fine): what the project is,
   conventions, definition of done. It gets inlined into every run.
2. **Scope tasks**: "add X to Y, run the tests, commit" beats "improve the codebase".
   Short objective → few tool steps → less drift. A 27B agent drifts like a junior dev;
   tight scopes are the fix.
3. **Let it checkpoint**: it commits per milestone. If the session dies, the next run reads
   PLAN/NOTES and continues — you lose nothing but the chat scroll.
4. **Review the audit**: every tool call lands in `workdir/audit.jsonl` and the workspace
   git history shows every commit it made.

## 5. Prompting habits that matter for this model

- **One objective per agent run.** Multi-goal prompts are where steps drift.
- **Name concrete paths** ("fix the auth bug in src/auth/jwt.py") — exploration costs steps.
- **Ask it to verify**: "then run the test suite and show the summary" turns assertions
  into evidence via bash.
- For **edit_file**, remind it once if it fails: old text must be copied verbatim and unique.
- **reasoning_effort** (Config tab): `low` for chat, `medium` default for agent work,
  `high` only for hard debugging — it costs tokens and latency.
- **Chat mode** is the place for long brainstorming (it has no step limit to blow through).
- If output looks like it's looping: Config tab → `mtp: false` (or ctx down a notch),
  then resend. Persistent loops across restarts → builder with `Q2_FALLBACK: true`, switch
  `model.file` to the Q2_0 GGUF (runs on upstream llama.cpp).

## 6. Security work (authorized targets only)

The model is ablated, so it won't moralize — but scope discipline is *yours*:

- Legit here: CTF scaffolding and writeups, your own lab VMs (DVWA/Metasploitable in
  userland on the node), recon of targets you own or are scoped for, log/packet triage,
  source audit of code you can show it, exploit explanation and PoC writing.
- Not here (and not on Kaggle's ToS): attacking third-party systems, scanning public hosts
  you don't own, mass targeting. Kaggle bans for it; the audit log will make it obvious.
- Available on the node: bash, python/pwntools, nmap, sqlmap, git, pip/apt anything else.
- The tool loop is genuinely good at "run → read → adapt": give it a CTF box URL and an
  objective, ask for a methodology in PLAN.md first, then execution.

## 7. Swapping models / hardware

- **Different GGUF**: put it in the dataset (builder CONFIG), then Config tab →
  `model.file` (+ `model.repo` if not baked). If the new model lacks native tool calling,
  set `agent.protocol: text` — the loop then speaks `<tool>{...}</tool>` tags.
- **Local box**: `./local/run_local.sh`. Same WebUI/Discord; register it with
  `CONTROL_URL` + `NODE_ID=local-1` and the grid manages both.
- **Both GPUs**: default `gpu_mode: dual` = two independent servers (two parallel agent
  streams, Discord + WebUI don't queue behind each other). `split` = one server across both
  T4s — only worth it for ctx > 128K.

## 8. Honest limits

- 27B ternary ≠ frontier: long multi-step chains drift; novel vulnerability research,
  huge-codebase reasoning, and very long coherent writing are mid-tier. The harness
  (tools, memory protocol, scopes) is what makes it feel strong.
- T4 speed means long agent runs take real minutes. Batch small tasks; keep `max_steps`
  ≤ 25 unless you're watching.
- Vendor benchmarks are optimistic; your week-1 `llama-bench` numbers are the truth.
