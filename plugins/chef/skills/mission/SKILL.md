---
name: mission
description: 작업 하나를 단계(컨텐츠 확인 → PoC → 구현 → 검토)와 마일스톤으로 나눠 조사·설계·구현·리뷰를 서브에이전트에 파견하고, 사람에게는 정해진 확인 지점에서만 승인을 받고 중간에는 보고만 한다. "미션으로 돌려줘", "이 작업 미션으로 진행해", "마일스톤 나눠서 알아서 진행해", "에이전트들 시켜서 끝까지 해줘", "자율로 진행하고 보고만 해줘", "/chef:mission" 요청에 사용한다. "미션 이어서"면 이어서 하기, "미션 중단"이면 중단 절차를 따른다. 어댑터(저장소 안 `.claude/orchestrator` 또는 개인 레지스트리)가 있어야 동작한다. 한두 파일짜리 작은 수정에는 쓰지 않는다.
---

# Claude mission

실행 전에 [공통 절차](../../shared/skills/mission.md) 전체를 읽는다. 공통 단계·승인 범위·독립성·증거 요구는 그 문서 한곳에서 관리한다. 이 파일은 런타임 실행 차이만 정한다.

`<plugin-root>`는 이 SKILL.md에서 두 단계 위인 플러그인 폴더다. 실제 절대 경로를 확인한다.
공통 절차의 `chef …`는 `python "<plugin-root>/chef_cli.py" …`로 실행한다. 프로젝트 명령에는 `--runtime claude`를 붙인다.

공통 CLI 호출에 `--runtime claude`를 쓴다.

## 실행 경로와 역할

- `<p4-wrapper>`: `<plugin-root>/skills/mission/scripts/p4c.py`.
- `<distill-skill>`: `<plugin-root>/skills/distill/SKILL.md`. 슬롯은 `/chef:slots`, 어댑터는 `/chef:adapter-init`이다.
- 어댑터 검색·설정은 [공통 어댑터 계약](references/adapter-schema.md)의 Claude 절을 따른다. `${CLAUDE_PLUGIN_ROOT}`를 실제 루트로 쓸 수 있다.
- 역할을 파견하기 전에 모든 Claude·Codex·Grok 미션과 같이 [공통 워커 계약](references/cross-runtime-workers.md)의 dispatcher를 호출한다. `native: true`일 때만 현재 Claude Agent 도구를 사용하고, 외부 런타임이 선택되면 Claude Agent를 중복 실행하지 않는다. 아래 Claude 전용 모델·역할 설정은 Claude가 선택된 native 파견에만 적용한다.
- 조사·구현·검증 파견은 실제 등록된 Agent 역할과 도구를 쓴다. 검증은 `roles.verify`(없으면 `chef:verifier`), 심층 리뷰는 `roles.review`(없으면 `chef:code-reviewer`), 작은 리뷰는 `roles.reviewSmall`(없으면 `chef:reviewer-small`), 감사는 `roles.audit` 또는 `roles.review`다.
- Claude가 선택된 뒤 native 역할을 사용할 수 없으면 그 후보를 사용하지 않고 공통 dispatcher의 오류·복구 절차를 따른다. 다른 런타임을 직접 골라 우회하지 않는다.
- 모델·effort는 `config/defaults.json`과 전역·프로젝트 설정을 해석한 dispatcher의 `route`를 따른다. 역할 파일의 헤더는 기본 config에서 생성한다. `chef config show --runtime claude`로 값과 출처를 확인한다.
- 편집·리뷰 역할은 역할별 builtin 도구만 명시한다. verifier는 부모 MCP 연결을 유지하고 ToolSearch가 있으면 필요한 검증 도구만 찾는다. MCP 상속·검색이 미확인이면 검증 가능으로 보고하지 않는다. 도구 축소의 사용량 효과는 측정 전 미확인이다.

### 긴 대기 작업의 캐시 프로필

기본 역할의 5분 캐시는 유지한다. 최초 파견 때 같은 작성자에게 리뷰 후 수정을 돌리거나 한 검증에서 연속 API 요청의 시작 시각 간격이 5~60분일 것으로 예상할 때만
`chef:dev-small-long`, `chef:dev-medium-long`, `chef:verifier-long` 중 원래 역할과 같은 프로필을 선택할 수 있다.
이들은 원본 역할에서 생성하며 모델·effort·도구·책임·상한은 같고 Claude의 `experimental.cacheTtl: 1h`만 추가한다.
`rolePolicy`도 원래 역할 그대로 적용한다. 어댑터가 다른 역할을 지정했다면 이 프로필로 대체하지 않는다.
짧은 조사·일회성 리뷰, 계속 응답하는 긴 작업에는 기본 역할을 쓴다. 전체 `subagentPromptCacheTtl`은 변경하지 않는다.
1시간 캐시 쓰기는 단가가 높으므로 실제 요청의 `promptCacheRequested`와 `usage.cache_creation`을 확인하고,
재개 후 읽기·쓰기와 완료 품질을 비교한다. 설정 존재나 요청 TTL만으로 절감·유효 TTL을 확정하지 않는다.
이 프로필은 Claude Code 2.1.248 이상용이며 Codex·Grok·Hermes의 기본 역할에는 캐시 설정을 추가하지 않는다.

**역할 정책** — 모델·effort의 정본과 우선순위는 [공통 설정 계약](references/cross-runtime-workers.md#역할별-모델과-effort)을 따른다. native 파견은 dispatcher가 반환한 역할 정의와 설정을 사용한다. 개인·프로젝트·요청에 명시적 역할 설정이 없고 기존 `rolePolicy.model`이 `inherit`이면 Claude native 호출에 코디네이터 모델 별칭을 넘기는 기존 동작을 유지한다. 명시적 역할 설정이 있으면 config를 우선한다. 이전 문서의 Sonnet·Opus 호출 지시를 별도 override로 넣지 않는다. `rolePolicy.subagents: false`의 하위 파견 금지 브리프는 유지한다.

4. **마일스톤 리뷰** — 검증이 끝난 단위부터 새 맥락에서 파견한다. 첫 심층 리뷰·감사는 `roles.review`(없으면 `chef:code-reviewer`), 좁은 재리뷰와 뜻·승인 의미가 그대로인 작은 문서 첫 리뷰는 `roles.reviewSmall`(없으면 `chef:reviewer-small`)을 쓴다. 프로젝트가 같은 심층 리뷰 역할을 요구하면 역할은 유지하고 `stage: "followup"`을 보낸다. 원인 불명·공통 계약 변경·판단 충돌로 확대할 때는 근거와 `stage: "escalated"`를 보낸다. 첫 리뷰는 `initial`이며 bound review의 이전 리뷰 기록이 있으면 기본 단계는 `followup`이다. 역할을 바꾸거나 모델 이름을 직접 골라 기존 계약을 우회하지 않는다. fork는 쓰지 않는다.

검증 역할도 dispatcher의 설정을 따른다. 고정 native 역할이 설정과 다르면 같은 서비스의 외부 CLI 워커가 실행하며 native Agent를 추가로 띄우지 않는다. 호스트 전용 MCP 도구가 필수여서 외부 실행이 불가능하면 검증 공백을 반환한다.
사용량 측정의 Claude JSONL 계약은 [Claude 사용량](references/claude-usage.md)을 따른다.
