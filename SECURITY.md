# Security Policy

## Supported versions

| Version | Supported |
|---|---|
| 0.1.x (latest release) | ✅ yes — bug and security fixes |
| < 0.1 | ❌ no — update to the latest release |

## Reporting a vulnerability

**Do not open a public issue for security vulnerabilities.**

Use **GitHub Security Advisories**:

1. Go to [Security → Advisories → New draft advisory](https://github.com/jgafur/second-brain/security/advisories/new) in this repository.
2. Describe the vulnerability, its impact, and (ideally) a minimal reproduction.
3. We will acknowledge the report within **3 business days** and keep you
   informed during the fix. When the fix ships, we will credit you in the
   advisory unless you prefer to stay anonymous.

## Scope notes

second-brain is a **local-first, single-user** application designed to be
self-hosted on your own machine:

- The web API is intended to be bound to your local network only. Binding the
  API port to a public interface is **out of scope** and unsupported; the API
  has no authentication by design (see the threat model below).
- The LLM layer is Ollama running local models. Vulnerabilities inside Ollama
  or its models should be reported to the Ollama project.
- The source documents folder is mounted read-only and never written to.
  Any code path that writes into the source mount is a P0 bug by definition —
  report it immediately.

## Threat model (summary)

- **Trusted boundary:** you, the operator, and the containers on your machine.
- **Untrusted inputs:** the documents you point it at (file content can be
  adversarial — prompts in documents are passed to the local LLM, which can
  influence *generated* notes and tag rationales; it cannot exfiltrate data
  because the models are local and the app makes no outbound calls except to
  your own Ollama), and MCP clients you configure.
- **No telemetry, no analytics, no outbound network calls** from the app.

## Auditing

Every LLM call, tag decision, scan, chat message, MCP tool call and setting
change is recorded in the append-only audit log — inspect it in the UI
(Audit page) or export it (`GET /api/audit/export?format=jsonl`). This is the
intended tool for investigating suspicious behavior.
