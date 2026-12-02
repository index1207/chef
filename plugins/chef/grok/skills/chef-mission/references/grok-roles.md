# Grok 역할 파견

native manifest는 `<plugin-root>/grok/agents` 폴더를 등록한다. 각 `.md` 파일의 YAML frontmatter가 역할·모델·effort를 정의한다.
`grok inspect --json`의 실제 `agents` 목록에서 아래 여섯 이름과 정의 파일 경로를 확인한다.
`plugins[].provides.agents`는 등록 폴더 수여서 이 플러그인에서는 1이다. 그것을 실제 역할 수로 읽지 않는다.

| 미션 역할 | native subagent_type | 정의 파일 | effort |
| --- | --- | --- | --- |
| research | `chef:researcher` | `grok/agents/researcher.md` | medium |
| implementSmall | `chef:dev-small` | `grok/agents/dev-small.md` | medium |
| implement | `chef:dev-medium` | `grok/agents/dev-medium.md` | high |
| verify | `chef:verifier` | `grok/agents/verifier.md` | low |
| review, audit | `chef:code-reviewer` | `grok/agents/code-reviewer.md` | high |
| reviewSmall(좁은 재리뷰, 뜻·승인 범위가 그대로인 작은 문서 변경의 첫 리뷰) | `chef:reviewer-small` | `grok/agents/reviewer-small.md` | medium |

여섯 정의는 `model: inherit`로 현재 선택된 native Grok 4.7을 상속한다. 부모의 현재 effort는 바꾸지 않고 역할의 effort만 적용한다.
다른 모델을 선택하거나 Claude·Codex CLI를 대신 실행하지 않는다. 실행 환경의 모델 핀·역할 설정이 상속을 바꿀 수 있으므로 실제 자식의 모델도 확인한다.

## 어댑터 역할 해석

`runtimes.grok.roles`와 `local.runtimes.grok.roles`의 명시적 설정을 포함해 병합된 어댑터를 읽는다.
아래는 공통 어댑터와 공통 스킬의 기존 이름을 Grok 역할로 옮기는 호환 매핑이다.

- research: 누락 또는 `chef:researcher`, `chef_researcher` → `chef:researcher`.
- implementSmall: 누락 또는 `chef:dev-small`, `chef_developer_small` → `chef:dev-small`.
- implement: 누락 또는 `chef:dev-medium`, `chef_developer_medium` → `chef:dev-medium`.
- verify: 누락 또는 `chef:verifier`, `chef_verifier` → `chef:verifier`.
- review: 누락 또는 `code-reviewer`, `chef:code-reviewer`, `chef_code_reviewer`, `chef:reviewer` → `chef:code-reviewer`.
- reviewSmall(좁은 재리뷰, 뜻·승인 범위가 그대로인 작은 문서 변경의 첫 리뷰): 누락 또는 `chef:reviewer-small`, `chef_reviewer_small` → `chef:reviewer-small`.
- audit: 누락이면 review 매핑을 따르고, 명시된 `chef:reviewer`, `chef:code-reviewer`, `chef_code_reviewer`, `code-reviewer`도 `chef:code-reviewer`다.

다른 사용자 정의 역할은 실제 native 등록·지시·권한·모델·effort 계약을 읽고 확인한다.
지원되지 않는 명시적 역할을 표의 기본값이나 `general-purpose`로 조용히 바꾸지 않는다. 필요한 역할을 사용할 수 없거나 파견이 실패하면 근거·미완료 범위와 함께 그 단계를 미확인으로 반환한다.
프로젝트의 reviewLoopSkill은 실제 설치 파일을 읽되, 그 안의 Claude 모델·에이전트 이름·"일반/범용 에이전트" 지시·파견·중첩 실행은 이 Grok 매핑과 깊이 제한으로 대체한다. 리뷰 역할은 위 review 매핑, 그 밖의 용도는 해당 역할 매핑을 쓴다.

## 역할 정책

어댑터 `rolePolicy`(`runtimes.grok.rolePolicy`가 최상위 값을 덮는다)는 mission 스킬이 역할을 파견할 때만 적용한다. Grok 기본 역할은 `model: inherit`이며 깊이는 1이다. 모델·effort의 실제 선택은 공통 config 계약을 따른다. 기존 `rolePolicy.model`은 전역 모델 설정을 덮어쓰지 않는다. 상속은 역할별 `model: "inherit"`로 지정한다.
`model: "definition"`이나 `subagents: true`여도 이 문서의 Grok 정의대로 실행한다. 정의의 모델·effort를 정책으로 바꾸지 않고 자식 파견을 열지도 않는다. 실제 자식의 모델은 위 방법으로 확인해 보고한다.

## 실제 도구로 실행

도구의 현재 스키마가 기준이다. native Grok의 모델 노출 이름은 다음과 같다.

- 생성: `spawn_subagent`에 `subagent_type`, 짧은 `description`, 완결된 `prompt`, 실제 프로젝트 `cwd`, 필요하면 `run_in_background: true`를 준다.
  기본 공유 작업 공간을 쓰고, 프로젝트 어댑터가 정하지 않은 Git worktree를 임의로 만들지 않는다.
- 수집: 반환된 작업 id를 `get_command_or_subagent_output`의 `task_ids` 배열에 넣는다. `timeout_ms`로 도구의 완료 대기를 쓴다.
  `wait_commands_or_subagents`가 노출된 환경이면 실제 스키마의 작업 id·대기 옵션을 쓴다. 아직 실행 중인 응답은 실패나 완료가 아니다.
- 취소·중단 결과: 중단 표시만으로 이미 도착한 결과를 버리지 않는다. 같은 작업을 다시 파견하기 전에 최종 본문·근거 파일·실제 완료 범위·입력 상태를 확인한다. 현재 입력에 유효한 결과는 재사용하고 미완료 범위만 후속 파견하며, 결과가 없거나 입력에서 무효한 경우에만 재실행한다. `cancelled`는 `clean`이 아니다.
- 중단: 사용자 중단·명시된 timebox 등 실제 중단 사유가 있을 때 `kill_command_or_subagent`의 현재 스키마로 요청한다.
  대기 응답이 일찍 돌아왔다는 이유만으로 종료하지 않는다. 종료 결과와 남은 작업을 확인한다.
- 후속 지시: `send_subagent_message`는 선택 기능이므로 존재를 가정하지 않는다. 있으면 관련 승인 수정을 담당 구현자에게 이어 맡길 수 있다. 없으면 결과 수집 뒤 남은 범위를 새 에이전트에 맡긴다.
  fresh 리뷰에는 `resume_from`을 넣지 않는다. PoC 원본 스킬이 새 구현자를 요구하면 그 계약을 따른다.
- 파일·셸: `read_file`, `grep`, `list_dir`, `run_terminal_command` 등 현재 노출된 도구와 MCP의 `search_tool`·`use_tool`을 쓴다.
  설치본 내부의 `run_terminal_cmd`, `task`, `get_task_output`, `wait_tasks`, `kill_task`는 정규화 이름일 수 있다. 모델에 노출되지 않은 내부 이름을 호출하지 않는다.

Claude의 `Task`·`TaskStop`·`SendMessage`, Codex의 `spawn_agent`·`wait_agent` 등은 이 Grok 도구를 뜻하는 것으로만 읽는다.
공통 규칙·하위 스킬이 그 이름을 직접 호출하라고 해도 현재 Grok 도구로 치환한다. 없는 도구를 만들어 호출하거나 셸 루프로 대기하지 않는다.

브리프에는 역할·목표·소유 파일·확정 계약·승인 범위·금지 범위·타깃 검증·관련 finding·반환 항목과 필요한 자료의 실제 경로를 담는다.
다른 작업자의 변경을 되돌리지 말라고 명시한다. 전체 부모 대화·큰 로그·완료한 작업을 상속하지 않는다.
사람용 문서 작성·검토는 공통 규칙·작성 안내·선택한 양식과 예시의 실제 경로, 원문·현재 답·JSON 초안·상세 경로를 함께 넘긴다.
코디네이터가 관련 규칙·원문·승인·양식의 실제 경로와 해당 절을 한 번 확정해 구현·수정·첫 리뷰·재리뷰 브리프가 모두 같은 묶음을 가리키게 한다.
새 참조 누락·충돌은 부모에게 돌려 양쪽 묶음을 맞춘다. 프로젝트 자료를 플러그인에 복사·요약·익명화하지 않는다.

chef는 Grok의 기본 깊이 1에서 동작하도록 루트만 spawn한다. 런타임 설정이 더 깊은 파견을 허용해도 여섯 역할 모두 자식을 띄우지 않는다.
분할이 필요하면 파일 경계·계약·선행 조건·검증을 담은 분할 브리프를 부모에게 반환하고, 부모가 새 단위를 파견한다.
부모는 전체 파일 소유·각 결과·남은 범위를 모아 판정한다. 일부 반환·실패·턴 상한을 전체 완료나 새 승인 필요로 바꾸지 않는다.

## chef 리뷰 계약

chef 실행은 기본 `implement` 스킬의 제안·nits까지 모두 수정하는 반복 절차를 사용하지 않는다. 이 문서와 공통 미션의 finding·제안 분리, 리뷰 상한·멈춤 조건을 적용한다. 이를 위해 기본 스킬을 강제로 활성화하거나 런타임의 vendor 파일을 고치지 않는다.

## 적용 증거와 독립성

YAML의 `effort`는 native 역할 해석에서 자식 런타임의 `reasoning_effort`로 전달된다. 모델이 effort를 지원하는 경우 자식 sampling에 적용된다.
설정 파일 파싱이나 inspect에 이름이 보이는 것만으로 실제 적용을 증명하지 않는다.
실행 뒤 실제 자식 세션의 `summary.json`에 기록된 `current_model_id`·`reasoning_effort`와 연결된 실행 결과를 확인한다.
모델이 effort를 지원하지 않거나 적용 기록을 확인할 수 없으면 요청값과 미확인 이유를 보고한다. 다른 모델로 바꾸거나 절감이 확인됐다고 말하지 않는다.

심층 리뷰·감사는 새 `chef:code-reviewer`로 실행한다. 좁은 재리뷰와 [사용량 정책](../../../../skills/mission/references/usage-policy.md)의 기준에 맞는 작은 문서 첫 리뷰는 새 `chef:reviewer-small`이 맡는다. 그 첫 리뷰 브리프에는 변경 전 본 대비 diff 또는 정책에서 정한 비교 근거를 넣는다.
정책에 따른 확대 요청을 받으면 코디네이터는 반환된 범위와 근거를 위 review 매핑으로 정한 새 심층 리뷰어(기본 `chef:code-reviewer`)에 넘긴다.
구현자를 재사용하거나 `resume_from`으로 구현 대화를 물려주지 않는다.
첫 구현의 구현자는 반환 전에 변경 함수·블록 또는 문서 전체를 고정 자료와 대조하고 명확한 결함·규칙 위반을 먼저 고친다. 지적 수정 라운드는 바뀐 줄과 그 줄이 닿는 호출부만 점검한다.
리뷰는 결함·명시적 규칙 위반·계약·호출부를 한 번에 모으며 제안은 분리한다. 읽지 못한 경로는 검증 공백으로 적고, 문서의 의미·보존·문체도 전체 자료로 한 번에 본다.
열린 지적 0건(미해결 포함)에 제안만 남으면 clean이고 제안은 루프 안에서 적용하지 않는다. finding의 고정 id·`severity`·원인·이전 해소 근거를 유지해 미해결·새 지적·회귀를 구분한다.
재리뷰는 `review-scope`의 파일별 diff·직전 지적·영향 계약을 보고, 미변경 부분은 실제 근거가 있는 Medium 이상일 때만 다시 연다(Low는 제안).
Low만 남으면 코디네이터가 `verification-workflow.md`의 closed-low 조건(비회귀, 지적 줄 범위·계약 불변, 연속 금지, 리뷰 중 입력 변경 없음)을 확인하고 diff로 해소를 확인해 `closed-low`로 닫으며 reviewer를 다시 띄우지 않는다. 조건이 안 되면 독립 재리뷰를 하거나 사용자에게 묻는다. 3라운드·timebox 상한은 진단 없이 연장하지 않는다.
읽기 전용은 역할 지시이며 별도 샌드박스 보장이 아니다. reviewer가 반환한 완성 본문은 코디네이터가 실제 근거 파일에 반영하고 `review`로 기록한다.
검증자는 지정된 실행기의 receipt·결과·로그만 만들고 코디네이터의 상태·승인·완료 기록을 쓰지 않는다.
최신 유효 receipt와 독립 clean 리뷰 또는 코디네이터 closed-low·완료 조건 증거를 모두 확인한 코디네이터만 `complete`를 호출한다.

모델·effort는 전역 `~/.chef/config.json` 한 파일만 읽는다. 없으면 최초 템플릿으로 생성하고 이후 설치본별 기본값은 겹쳐 읽지 않는다. `chef config show --runtime grok`로 최종값과 출처를 확인한다. native 역할 헤더와 다른 설정이면 dispatcher는 같은 서비스의 외부 CLI 워커를 사용하므로 native 역할을 추가로 띄우지 않는다. [공통 설정 계약](../../../../skills/mission/references/cross-runtime-workers.md#역할별-모델과-effort)
