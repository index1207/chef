# doctor 공통 절차

[현재 번들의 Chef CLI](../../skills/mission/references/cli.md)를 실행한다. 전역 config의 생성·누락 보완만 자동 수행하며 다른 점검 대상은 읽기 전용이다.

```
chef doctor --runtime <런타임>
```

같은 역할·경로 해석을 사용하는 `chef health --runtime <런타임> --project <폴더>`도 읽기 전용이다.
생성물 복구는 `--repair`로 실행하며 미션 진입·재개·워커 준비에서도 자동 수행한다. 사용자가 복구를 요청한
현재 범위에서는 다시 승인을 묻지 않는다. 별도의 프로젝트 확장은 선택 기능이며 설치의 필수 조건이 아니다.

- 줄은 `OK|WARN|FAIL <영역>: <내용>`이다. FAIL이 있으면 종료 코드 1. `--json`이면 JSON.
- 현재 프로젝트는 실제 실행과 같은 어댑터 탐색 규칙으로 점검한다. 프로젝트 내부 어댑터와 슬롯 binding도 지원하며 외부 레지스트리는 선택 기능이다. 명시한 외부 경로가 잘못된 경우는 FAIL이고, 레지스트리를 설정하지 않은 새 설치는 실패로 보지 않는다.
- 결과를 사용자에게 요약할 때 FAIL과 WARN만 영역별로 묶어 원인과 다음 조치를 함께 말한다.
- `active` WARN(끊김 의심)은 **닫지 않는다.** 출력된 `close-stale` 미리보기 명령과 함께 보여 주고,
  닫기(`--force-close-stale`)는 사용자가 그 미션을 지정해 승인했을 때만 현재 런타임의 mission 스킬 절차로 한다.
- 비교 기준은 실행한 doctor가 속한 플러그인 폴더다. 저장소에서 실행하면 작성 중인 소스가 기준이며, 설치 상태를 점검할 때는 선택된 설치본의 doctor를 실행한다. Grok native 경로 비교도 이 기준을 쓰므로 다른 체크아웃에서 실행한 경로 불일치를 설치 실패로 단정하지 않는다.
- `worker-roles`는 파견과 같은 전역·프로젝트 라우팅, 서비스 제한과 계정 프로필 판정으로 선택된 역할 정의만 필수 검사한다. 모든 후보가 잘못됐으면 FAIL, 유효한 대안이 남거나 native 등록의 호스트 관찰이 필요하면 WARN이다. 비활성 서비스는 미검사로 표시하고 미사용 정의의 오류는 WARN으로 보고한다. Hermes의 프로젝트 역할·원본 계약은 native backend에서 선언한 경우에만 검사한다. 이 점검은 설정과 파일에 한정되며 로그인·실행 중 호스트·도구 가용성·실제 파견 성공을 증명하지 않는다. 생성물의 경로 문제는 선언된 생성 원본에서 수정한다.
- `version` WARN은 기준 플러그인과 설치 버전이 다르거나 설치를 찾지 못했다는 뜻이다. 버전·경로를 확인하고, 업데이트는 저장소 AGENTS.md의 배포 절차를 따른다.
- `guard-cases` FAIL은 `chef guard-check --runtime <런타임> <어댑터>`로 어긋난 표본을 본다.
- `codex-agents` WARN은 `$CODEX_HOME/agents`(없으면 `~/.codex/agents/`)에 등록한 chef 역할 사본이 플러그인 `codex/agents/`와 내용이 다르거나(낡은 등록), 일부 역할이 빠졌거나, 플러그인에 없는 chef 역할 파일이 있다는 뜻이다. 사본을 고치지 말고 플러그인의 chef 역할을 모두 다시 복사한다. 등록이 없으면 첫 native 조사에 대한 WARN이다. `config register-native --runtime codex`로 누락된 역할을 등록한 뒤 새 세션에서 확인한다.
- `role-policy` FAIL·WARN은 `adapter.json`·`local.json`의 `rolePolicy`(및 `runtimes.codex|grok.rolePolicy`)를 고친다. `model`은 호환 메타데이터 `definition`/`inherit`의 형식만 검사하며 실제 모델은 전역 config를 따른다. `subagents`는 true/false, 다른 키는 무시된다.

- `global-config`는 세 런타임이 공유하는 `~/.chef/config.json`의 경로·형식·초기화 상태다. 파일이 없으면 생성하고 구형·누락 항목은 기존 선택을 보존해 보완한다. 손상된 JSON·잘못된 값·미지원 configVersion은 덮어쓰지 않고 FAIL로 보고한다. `model-settings` WARN은 전역 값과 native 등록 차이이며 외부 CLI 또는 명시적 등록 갱신·세션 재로드로 적용한다. 프로젝트 모델 헤더를 수정해 전역 값을 우회하지 않는다.
