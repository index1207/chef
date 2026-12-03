# Chef CLI

스킬의 `chef …`는 **현재 세션이 로드한 번들**의 아래 호출을 뜻한다. 훅은 미션 전환과 질문 쓰기에서 현재 번들 경로를 확인한다.

```text
python "<plugin-root>/chef_cli.py" --help
python "<plugin-root>/chef_cli.py" context --runtime <claude|codex|grok|hermes> --session "<현재 세션 id>"
```

프로젝트 명령에 현재 런타임을 `--runtime`으로 지정한다. 다른 폴더를 조회할 때만 `--project`를 붙인다. `context`는 번들·버전·프로젝트·어댑터·기록된 ACTIVE를 JSON으로 반환하며, 세션을 주면 소유자 일치도 반환한다. 미션 안의 진행 요약은 `chef mission context --json`이다. Hermes에서는 native 문맥의 Python 경로를 쓰고 open/resume/close는 `chef_mission`으로 호출한다.

하위 명령의 옵션은 해당 `--help`로 확인한다. 기존 스크립트를 쓰는 자동화도 지원한다. 프로젝트별 검증·VCS 정책과 호스트 권한은 어댑터와 훅의 계약을 따른다.

버전이 다른 번들을 병행할 때는 미션마다 같은 버전의 CLI·훅·역할을 사용한다. 기존 워커 결과를 먼저 수집한 뒤 전환한다. 새 `schema-table`로 발행한 질문은 그 형식을 지원하는 번들의 CLI와 대시보드에서 연다.

## 파견·결과 수집

기존 Agent·서브에이전트 도구를 바로 쓰거나 `chef dispatch <단위> --role <역할>`을 호출한다. `dispatch`에는 런타임·세션·요청 ID나 JSON을 넘기지 않는다. 신뢰한 Chef PreToolUse 훅이 실제 호출자를 확인하고, 실행 CLI가 소유권을 다시 확인한 뒤 저장된 브리프를 사용한다. 등록되지 않은 훅을 수동 요청 파일로 대신하지 않는다.

같은 명령을 다시 호출하면 기존 작업을 조회·수집하며 재실행하지 않는다. `--wait 30`으로 최대 60초까지 기다릴 수 있고 `--status`·`--cancel`도 단위·역할로 동작한다. 작업 지시가 바뀌었거나 새 시도가 필요하면 종료된 작업에만 `--retry`를 쓴다. `needs-inspection`은 부분 변경을 확인한 뒤 같은 단위·역할의 `--reconcile`로 닫고 `--retry`로 새 시도를 요청한다. 검사 근거와 내부 ID는 Chef가 기록한다. 자동 계정·서비스 선택은 기존 정책을 따르며 외부 CLI로 실행한다. 현재 호스트 전용 역할·MCP가 필요하면 기존 native 도구를 쓴다.

독립 리뷰 dispatch는 최신 통과 검증에 묶이며 결과 기록도 Chef가 처리한다. native 결과는 호스트 도구에서 받고 기존 검증·리뷰 계약에 따라 판단한다. `worker.py`의 기존 명령은 이미 접수한 작업과 기존 자동화의 호환 API이며 코디네이터의 파견 절차로 사용하지 않는다. [역할·모드·복구 계약](cross-runtime-workers.md)

## 검증 계획

`plan presets`로 어댑터에 정의된 검증 계획을 찾고 `plan save <단위> --preset <이름>`으로 등록한다. 새 계획은 `plan template <단위>`를 생성해 실제 명령·환경·결과 조건을 채우고 `plan save <단위> --input -`로 등록한다. `preflight`, `verify`, `review-start`, `review-scope`, `review-run`에서 `--plan`을 생략하면 그 단위의 등록 계획을 사용한다. 교체할 때는 `plan show <단위>`가 반환한 `sha256`을 `--expect-sha256`에 지정한다. 기존 계획을 직접 쓸 때는 `--plan <경로>`를 붙인다. 파일 증거는 `ledger record ... --evidence-input -`로 입력한다.

## 문서

- `mission init`이 기본 보고서 `report.md`의 초안을 만든다. 추가 보고나 상세는 `document create --kind report|detail --name <이름> --title <제목>`으로 만든다.
- `document check <경로...>`는 검사·공유·승인 상태를 반환한다. `document share <경로...> --json`은 검사와 등록을 한 뒤 결과와 바이트 해시를 반환한다. 바뀐 파일은 다시 검토하고 공유한다.
- 질문은 `question template --kind question|design`에서 시작해 `question preflight --preview`로 검사한 뒤 발행한다. 확인받은 개정에 `question answer <문서.md> --expect-revision <개정> --text <사용자 원문>`을 기록한다. 명시된 선택은 `--select <문항> <선택지> <답>`, 문항 결정은 `--decision <문항> <상태> <답>`, 별도 승인은 `--approval <상태> <근거>`로 전달한다. 안정적인 재시도 ID가 필요하면 `--reply-id`를 지정한다. JSON 입력은 `question reply-template`과 `question answer --input -`를 쓴다. 정본·생성본·이력은 `question check`, 원문과 초안 대조는 `document compare`로 확인한다. [질문 정본 계약](question-records.md)

### DB·Proto 정의

스키마 표 하나에는 대상 하나만 둔다. 새 확인 A의 본문·상세에는 새 일반 `table`·`fields` 블록을 쓰지 않는다. 데이터 정의는 `schema-table`, DB↔Proto 관계와 비교는 산문이나 목록으로 쓴다. 일반 보고서에서는 스키마 정의를 아래 블록으로 만든 문서에 연결한다. `document create --kind schema --name book --input <JSON>`은 한 블록을 `details/book.md`로 생성한다.

```json
{
  "id": "book",
  "type": "schema-table",
  "title": "Book columns",
  "target": {"kind": "db", "name": "Book", "state": "existing"},
  "fields": [{"name": "Id", "type": "int", "key": "primary"}]
}
```

기존 테이블은 어댑터의 `documents.schemaCatalog`를 사용한다. 제안 테이블은 `target.state: "proposed"`와 프로젝트 상대 경로인 `target.source`를 지정한다. 두 경로의 JSON 형식은 `{"schema":1,"tables":[{"kind":"db","name":"Book","fields":{"Id":"int"}}]}`이다. `target.sha256`을 주면 기록한 카탈로그 버전과 일치해야 한다. 테이블·필드·타입이 불일치하면 발행·공유가 거부된다. 카탈로그를 제공하지 않았거나 없으면 `unverified`로 보고한다. 키·제약·승인 의미는 해당 프로젝트 검토 절차로 확인한다. 프로젝트가 기존 명령에도 새 입력 규칙을 적용할 때는 `documents.requireSchemaTables: true`를 설정한다. 기존 정본과 이력은 자동으로 이관하지 않는다.

## 모델 설정 조회

`chef config show [--runtime claude|codex|grok] [--role <정규 역할>] [--project <프로젝트>] [--stage initial|followup|escalated]`는 모델·effort·필드 출처·native 등록 차이를 반환한다. `chef config sync-native --runtime codex`는 이미 등록된 기본 Chef 역할의 모델 헤더만 갱신한다. [설정·우선순위·상속](cross-runtime-workers.md#역할별-모델과-effort)
