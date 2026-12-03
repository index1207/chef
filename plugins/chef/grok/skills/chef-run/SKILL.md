---
name: chef-run
description: "Grok Bot과 Grok CLI가 프로젝트 작업을 실행하거나 이어서 할 때 쓴다. S는 직접 처리하고 M·L은 chef-mission 코디네이터로 조사·구현·검증·리뷰를 파견한다. 상태만 읽는 조회에는 쓰지 않는다."
---

# chef 실행

Bot과 CLI가 같은 티어별 절차를 쓴다. 상태 조회는 `chef-status`, 어댑터 점검은 `chef-doctor`다.
리뷰 반복과 제안 처리는 [chef 리뷰 계약](../chef-mission/references/grok-roles.md#chef-리뷰-계약)을 따른다.
다른 작업 루트의 실행 봇을 깨우는 인계만 `chef-mission-brief`로 한다.
메인 작업 폴더 `<project>` 또는 슬롯 `<slot-path>`에서 실행 중인 Grok은 그 자리에서 처리하며 SendToAgent로 다시 넘기지 않는다.

프로젝트의 `AGENTS.md`·`CLAUDE.md`와 `.claude/rules/`, 그 문서가 가리키는 workflow·도메인 규약을 읽는다.
전역 실행 규칙은 `~/.grok/rules/`에 두고 실제 로드는 `grok inspect`로 확인한다. 프로젝트·전역 규칙을 이 스킬에 복제하지 않는다.

`<plugin-root>`는 이 `SKILL.md`가 든 폴더에서 세 단계 위인 플러그인 폴더다. 그곳에 `.grok-plugin/plugin.json`이 있는지 확인한다.
경로를 모르면 Grok CLI의 `grok inspect --json`에서 활성 `chef`의 `path`를 읽는다.
별도 스킬 라이브러리를 사용하고 Grok CLI에 접근할 수 없는 Bot은 설정된 `HAN_REPO/plugins/chef`를 사용한다.

1. 명시적인 미션 시작·재개 요청이면 같은 플러그인의 `chef-mission/SKILL.md` 진입 CLI부터 실행한다. 등록 이벤트가 어댑터를 준비하거나 등록 슬롯으로 넘길 수 있다.
   `continue` 뒤 현재 경로가 메인 프로젝트인지 등록된 슬롯인지 확인한다. 하위 폴더면 그 루트를 찾는다. 어느 쪽도 아니면 사용자에게 묻고 임의 경로를 만들지 않는다.
2. 기존 미션을 먼저 확인한다. 출력에 없는 미션 id·단계·목표를 만들지 않는다.

```text
chef grok-state snapshot --project "<작업 루트>"
chef mission active --runtime grok --project "<작업 루트>"
```

3. 진행 중인 미션이 있거나 M(여러 파일·검증 게이트)·L(여러 계층·PoC·사람 확인)이면 같은 플러그인의 `chef-mission/SKILL.md`를 읽고 전체 공통 절차를 적용한다.
   이 세션은 코디네이터이며 구현·검증·독립 리뷰는 native 역할 도구 또는 짧은 `chef dispatch <단위> --role <역할>`에 맡긴다. 파견용 파일·세션·요청 ID·결과 등록 명령을 조립하지 않는다. 한 역할을 native와 dispatch에 중복 파견하지 않는다. 상태 CLI만 실행하거나 직접 구현으로 끝내지 않는다.
   사용자가 자동 배정을 끄거나 서비스를 고정하면 공통 계약의 `native`·`claude`·`codex`·`grok` 모드를 이후 모든 역할 요청에 전달한다. 다시 켜면 `auto`를 쓴다. 명시적 선택이 없으면 프로젝트·환경 설정을 덮지 않는다.
   비용이 큰 파견 전에는 실제 대상 경로, 파일·자원 소유와 허용된 편집 범위, 문서화된 명령·API 사용법,
   변경 파일·계약을 덮는 검증 명령을 확인해 근거를 브리프에 넣는다. 확인은 찾을 수 있는 자료에 한정하고 추측하지 않는다.
4. S(한두 파일·단일 수정)이고 미션이 없으면 미션 없이 직접 처리한다. 확정된 범위·경로·계약을 따르고 필요한 타깃 검증과 실제 결과를 보고한다.
   명세가 비었거나 설계 판단이 필요하면 먼저 확인한다. 사용자가 S도 미션으로 원하면 `chef-mission`의 `--force-tier` 경로를 따른다.
5. 이미 승인된 범위·경로는 그 승인으로 진행한다. 미승인 설계·범위 변경은 확인받고, 기존 승인 범위를 재질문하지 않는다.
   Perforce submit·push·배포·외부 전송은 사용자가 명시한 범위에서만 실행한다. 계획·리뷰 승인을 해당 행동의 승인으로 확대하지 않는다.
6. 미션 기록은 `mission_state.py`와 `slots.py`로만 갱신한다. `ACTIVE`, `mission.md` 머리 필드, 상태 TSV·질문 정본·생성 문서를 손으로 고치지 않는다.
   Grok이 선택된 native 파견의 모델·effort·도구는 `chef-mission/references/grok-roles.md`를 따른다. 다른 런타임은 공통 worker backend의 역할 설정을 적용하며, 실제 적용 증거 없이 설정만으로 적용됐다고 보고하지 않는다.
