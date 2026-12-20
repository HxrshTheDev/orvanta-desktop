## Summary

- **What changed:**
- **Why it changed:**
- **Related issue:** Fixes #

## Files / Modules Affected

-

## Tests Performed

- [ ] `agent\.venv\Scripts\python.exe -m pytest tests\unit -v` (headless CI suite)
- [ ] `npm --prefix app\frontend run build` (`tsc && vite build`)
- [ ] `cargo test --manifest-path app\desktop\Cargo.toml`
- [ ] Interactive desktop / browser / voice checks (list exact commands & environment):

**If adding a new capability or skill:**
- [ ] Parser tests (synonyms, word order, ambiguity/incomplete inputs, negative cases)
- [ ] Execution & boundary verification tests (`CapabilityRegistry.validate_params`, failure modes)
- [ ] SafetyGate / `UnifiedActionPipeline` confirmation & protected-path tests

## Security & Compatibility Implications

- [ ] Confirmed this PR does **not** bypass `SafetyGate`, `UnifiedActionPipeline`, or `inference_policy` (`LOCAL` mode remains 0 LLM inference calls).
- [ ] Confirmed skills remain strictly declarative (no arbitrary `eval`/`exec`/script execution).
- [ ] Preserves upstream attribution (`LICENSE`, `NOTICE.md`, `THIRD_PARTY_LICENSES/`, `agent/src/openjarvis/LICENSE`).
- [ ] Backward compatibility preserved for existing settings (`%APPDATA%\Skydive`), Credential Manager keys, and internal module names (`skydive_agent`, `skydive-desktop`).

## Screenshots (if UI changed)

_Attach before/after screenshots if modifying `app/frontend`._

## Developer Certificate of Origin (DCO)

By submitting this pull request, I certify under `CONTRIBUTING.md` that I have the right to submit the contribution under the project's open-source license and retain copyright ownership of my original contributions (`git commit -s`; documented contributor requirement, not currently CI-enforced).
