# Claude·Codex·Grok 역할 워커

설치본에서 읽을 공통 라우팅·요청·복구 계약은 [미션 참조 문서](../plugins/chef/skills/mission/references/cross-runtime-workers.md)를 따른다.

읽기 워커는 workspace와 `workers.readOnlySources`에 등록한 정확한 외부 파일을 읽는다. 외부 참조는
`{절대 파일 경로: SHA-256}` 객체이며 파견과 열람 시 해시를 검사한다. 디렉터리 전체를 외부 참조로 등록하지 않는다.
native Read·Grep·Glob에도 같은 경로 범위를 적용한다. 기존 shell 조회는 지원하는 단일 literal 명령만 허용하며,
조건문·변수·리다이렉션·명령 연결이나 판정할 수 없는 옵션은 다음 구조화된 조회로 바꾼다.

```text
<python> <plugin>/chef_cli.py query read --path chapter.txt --start 1 --limit 200
<python> <plugin>/chef_cli.py query exists --path optional.txt
<python> <plugin>/chef_cli.py query search --path chapter.txt --text sample
```

조회는 살아 있는 worker context가 있어야 실행된다. 출력은 JSON이며 Unicode를 escape하므로 shell code page가
본문을 손상시키지 않는다. read/search는 파일 하나당 1 MiB, 결과 1,000줄 이내이며 search의 검색어는 정규식이 아닌
literal 문자열이다. 여러 명령을 shell 조건문으로 조립하지 않고 각 조회를 따로 호출한다.

프로젝트별 조회는 trusted adapter의 `workers.readOnlyQueries`에 provider ID별 `command`(고정 argv),
`authorityFiles`(정확한 구현·의존 파일 경로와 SHA-256), `timeoutSeconds`(1–30)를 등록한다. 실행 파일은 절대경로여야 하며,
Python provider는 정확한 script를 authorityFiles에 포함해야 한다. shell interpreter와 Python `-c`·`-m` 실행은 지원하지 않는다.
script 앞에는 중복 없는 `-I`·`-B`만 지원한다. worker query CLI는 정식 argv에 선택적인 `-B`만 추가할 수 있다.
Chef가 이 등록을 worker context에 고정하고 실행 파일·authority 해시를 다시 검사한다. 요청은 다음 한 명령으로 전달한다.

```text
<python> <plugin>/chef_cli.py query extension --provider catalog --request '{"operation":"inspect"}'
```

provider는 stdin JSON의 `schema`, `project`, `role`, `request`, `readOnlySources`를 받아 도메인의 조회 명령·인자·경로를
검증하고 stdout에 JSON 하나를 반환한다. 프로젝트 정책과 구현은 확장에 남고, Chef는 고정 실행·출력 제한·시간 제한·자식 정리를
담당한다. provider 등록은 실행을 신뢰한다는 뜻이므로 읽기 제한을 provider 자체에서도 검사해야 한다.
worker 입력으로 새 provider·실행 파일·외부 참조를 등록할 수 없다.
버전별 Chef host 경로를 저장하지 않으려면 `command` 대신 `extension: {entrypoint, arguments, python?}` 선언을 쓴다.
Chef가 파견 시 현재 설치의 host argv로 해석하고 host·extension 진입 파일 해시를 context에 추가로 고정한다.
기존 `command` 선언은 유지하며 두 실행 형식을 동시에 선언할 수 없다.
query CLI 경로와 Python 이미지도 파견 시 고정한 경로·해시로 검사한다. 동일한 코드가 있는 다른 설치 경로를 자동 허용하지
않으며, 이 바인딩이 없는 이전 worker context는 새 워커로 다시 시작해야 한다.
경로는 파견 시 동결한 literal path여야 한다. 등록되지 않은 symlink·junction·hardlink와 실행 별칭은 거절한다. 단, 현재
Windows Python interpreter가 공식 AppExecutionAlias이면 예외로 허용한다. 이 경우 정확한 alias 경로와 등록 시 `lstat`의
파일 크기·reparse tag를 고정하고 실행 때 다시 확인한다.

후보의 logical capabilities는 `read.file`, `read.exists`, `read.search`, `query:<provider ID>`, `verify.registered`다. 프로젝트 provider 조회는
정식 query context와 shell 도구가 있는 외부 worker만 광고한다. native 역할과 shell 없는 backend에는 해당 capability를
광고하지 않으며, 필요한 capability를 충족하지 못하는 후보는 파견 전에 제외한다. native 파일 도구와 실제 유료 worker 실행
검증은 함수 수준의 capability 검사와 구분한다.

등록된 계획이 있는 관리형 검증에서는 `verify.registered`를 선택한다. Chef supervisor가 저장된 단위·소유자·프로젝트와
계획 해시를 고정하고, 프로젝트 가드의 판정을 받은 공식 verify argv를 stdin 입력 없이 실행한다. 모델 워커는 그 결과와
실제 receipt를 받아 해석하며, 일반 Bash나 PowerShell 실행 권한은 부여되지 않는다. 명시적으로 셸 도구가 필요한 요청은
등록 검증 capability와 같은 것으로 처리하지 않는다. 모델의 성공 보고는 검증 실패나 누락된 실행 증거를 바꾸지 않는다.

워커 조정 namespace는 전역 Chef config와 같은 user root 아래의 물리 프로젝트 identity로 정한다. `worker.py --home`은
registry 파일 위치만 바꾸며 프로젝트별 조정 namespace나 admission을 분리하지 않는다. worker CLI는 누락된 전역 config를
자동 생성하지 않는다. 부모 실행 경로 또는 `chef doctor`가 기존 초기화 절차를 수행한다. 정리 상태를 확인할 수 없는 실행은
durable fence와 종료 증거가 없으면 예약·marker를 지우지 않고 보존한다.
