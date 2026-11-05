# Open-Weight Model Licence & Acceptable-Use Verification

> **Constraint #1 Verification:** Every statement below was verified directly against the official model cards and licence texts published by the model authors on Hugging Face / GitHub (checked 2026-11-05). Nothing is assumed.

---

## 1. Default Model: `qwen2.5:7b-instruct` (`Qwen/Qwen2.5-7B-Instruct`)

### Primary Sources Verified
- **Model Card:** <https://huggingface.co/Qwen/Qwen2.5-7B-Instruct/blob/main/README.md>
- **Licence File:** <https://huggingface.co/Qwen/Qwen2.5-7B-Instruct/blob/main/LICENSE>
- **Release Overview:** <https://qwen.ai/blog?id=qwen2.5-llm>

### Verified Licence Terms
- **SPDX Identifier:** `Apache-2.0` (Apache License, Version 2.0, January 2004).
- **Important Model-Size Check:** In the Qwen2.5 family, `Qwen2.5-3B` and `Qwen2.5-72B` use custom Qwen licences, whereas **`Qwen2.5-7B-Instruct` (7.61B parameters, 6.53B non-embedding) is explicitly licensed under `Apache-2.0`** in the model card YAML header (`license: apache-2.0`).
- **Permitted Uses:**
  - Worldwide, royalty-free, perpetual copyright and patent licence for academic, hackathon, internal, and commercial use (Sections 2 & 3).
  - Local execution via Ollama (`ollama pull qwen2.5:7b-instruct`) requires zero external API calls or cloud data sharing.
- **Obligations When Redistributing Model Weights:**
  - TimeGuard **does not redistribute model weights** in this repository (users pull weights locally via Ollama).
  - If weights or derivative model files are ever bundled in an appliance/image, Section 4 of Apache-2.0 requires including a copy of the Apache-2.0 licence, retaining copyright/attribution notices, and marking any modified model files.

---

## 2. Alternative Model: `llama3.1:8b` (`meta-llama/Llama-3.1-8B-Instruct`)

### Primary Sources Verified
- **Model Card:** <https://huggingface.co/meta-llama/Llama-3.1-8B-Instruct>
- **Licence Agreement:** <https://github.com/meta-llama/llama-models/blob/main/models/llama3_1/LICENSE> (`LLAMA 3.1 COMMUNITY LICENSE AGREEMENT`, Release Date: July 23, 2024)
- **Acceptable Use Policy (AUP):** <https://github.com/meta-llama/llama-models/blob/main/models/llama3_1/USE_POLICY.md> (<https://llama.meta.com/llama3_1/use-policy>)

### Verified Licence & Commercial Threshold Check
- **Licence Type:** Custom source-available commercial community licence (*Llama 3.1 Community License Agreement*) — **open-weight**, not OSI-approved open-source.
- **700M MAU Clause (Section 2):** Requires a separate commercial licence from Meta only if the licensee's products/services exceeded **700 million monthly active users** in the calendar month preceding July 23, 2024. Not triggered for student hackathon prototypes, startups, or mid-market deployments.
- **Attribution & Naming Obligations (Section 1.b):**
  - If distributing a product or service containing Llama Materials, you must:
    1. Provide a copy of the Llama 3.1 Community License Agreement;
    2. Prominently display **"Built with Llama"** in product documentation or UI;
    3. Include the notice: *"Llama 3.1 is licensed under the Llama 3.1 Community License, Copyright © Meta Platforms, Inc. All Rights Reserved."*

### Acceptable Use Policy (AUP) Compliance Matrix for Employment / Payroll

Meta's Llama 3.1 AUP contains four clauses directly relevant to HR, Time & Attendance, and Payroll software. Below is how TimeGuard's architecture enforces compliance when `OLLAMA_MODEL=llama3.1:8b` is selected:

| Meta Llama 3.1 AUP Clause | TimeGuard Architectural Control |
| --- | --- |
| **Employment Non-Discrimination:** Prohibits facilitating *"discrimination or other unlawful or harmful conduct in the provision of employment, employment benefits..."* | The LLM **never decides policy or pay** and never sees employee names, gender, age, or demographics (`ContextBuilder` strips `full_name` and enforces a PII guard). All exception detection and pay math run in deterministic Python (`rules/engine.py`, `rules/pay.py`), and every timecard change requires human approval. |
| **No Unlicensed Legal/Financial Practice:** Prohibits *"unauthorized or unlicensed practice of any profession including... financial, legal..."* | `config/policy.json` is explicitly labelled illustrative mock policy configuration, never legal compliance advice. |
| **Sensitive Personal Data Protection:** Prohibits collecting/processing/disclosing *"sensitive personal or private information about individuals without rights and consents..."* | 100% mock synthetic data; inference runs locally on `localhost` via Ollama with zero third-party network egress; employee notes are SHA-256 hashed in structured logs and audit payloads. |
| **AI Transparency & Disclosure:** Prohibits *"Representing that the use of Llama 3.1 or outputs are human-generated"* and failing *"to appropriately disclose to end users any known dangers"* | Every LLM suggestion is badged `AI` (or `FALLBACK`) in the Exception Inbox, Detail view, and Audit Ledger (`source="AI"`, `model_name`), with confidence scores and warning banners (`V8`) surfaced to human reviewers. |

---

## Recommendation Summary
- **Default (`qwen2.5:7b-instruct`):** Preferred default due to permissive **Apache-2.0** licensing and strong structured JSON adherence.
- **Alternative (`llama3.1:8b`):** Permitted for local evaluation and demo under the **Llama 3.1 Community License** and AUP, provided the governance controls above remain intact and `"Built with Llama"` attribution is displayed if distributed with Llama weights.
