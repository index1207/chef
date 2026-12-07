# 검증과 완료 처리

실행에는 [현재 번들의 Chef CLI](cli.md)를 사용한다.

어댑터가 계획을 정의한 경우 `plan save <단위> --preset <이름>`으로 등록하고 `preflight <단위>`로 검사한다. 새 계획은 `plan template <단위>`에 승인된 실행 명령·환경·결과 조건을 채워 `plan save <단위> --input <JSON|->`로 등록한다. 이후 통합 CLI는 같은 단위의 등록 계획을 사용한다. 계획 파일을 직접 넘길 때는 `--plan <계획.json>`을 지정한다.
`executionPolicy`가 coordinator 경로를 명시적으로 허용한 계획은 코디네이터가 `verify --coordinator`로 실행할 수 있고,
그 밖의 계획은 `roles.verify` 하나에 상태 CLI의 `verify` 실행을 맡긴다.
기본 역할·모델·effort와 어댑터 `rolePolicy.model`의 적용은 현재 런타임 진입점의 실행 계약을 따른다.
검증자는 코드·검증 범위·모델을 바꾸거나 하위 에이전트를 띄우지 않는다. 실패·예상 밖 상태는 증거와 미완료 이유를 반환한다.
검증 입력을 스냅샷으로 확정한 시점부터 결과 수집이 끝날 때까지 해당 입력을 바꾸는 작업을 동결한다.
공유 Unity는 코디네이터가 Refresh·컴파일·EditMode·Play 순서를 정하고, 관련 구현자와 그 하위 작업이 모두 반환하거나 정지되어 미완료임을 확인한 뒤 verifier 한 명만 실행한다. 검증 준비에서 필요한 `.meta` 생성·생성물 생성·CL 정리를 마친다.
Play 조작은 브리프의 순서·기대 결과·증거 경로를 따르며, 불명확하면 미확인으로 반환한다.
구현 에이전트가 만든 같은 형식의 결과도 실행기가 유효성을 확인한다. 검증 범위를 줄여 통과시키지 않는다.
코디네이터가 고정한 프로젝트 규칙·검증 절차의 실제 경로와 해당 절을 그대로 받는다. 참조 누락·충돌은
임의로 해석하지 않고 코디네이터에게 반환한다. 같은 실패를 다시 실행하기 전에 기존 receipt의 원인·입력·환경과 이전 조치를 확인한다.
미션 폴더의 `verification/`은 실행기 기록이며 사람이 덮어쓰지 않는다.

## 구현 단위 병렬화

`M1`을 시범 완료하고 승인된 계약을 고정한 뒤, `.cs`·`.meta`·생성물 파일 소유와 공유 파일·독점 자원 사용이 겹치지 않고 `after`가 모두 `done`인 구현 단위는 같은 턴에 함께 파견한다. `ready`는 후보 목록일 뿐이므로 실제 충돌·승인·공유 자원 사용 가능성을 확인한다. `after`는 앞 단위의 `done`을 뜻하며, 파견이나 구현 반환만으로 충족되지 않는다. 검증 자원이 서로 다르면 단위마다 verifier를 병렬로 맡긴다. 공유 Unity나 `adapter.verify.resources`의 같은 이름을 쓰는 단위만 관련 구현이 모두 돌아온 뒤 verifier 한 명이 실행한다.

브리프에는 기존 칸과 추가 주의사항을 써서 아래 항목 중 해당 작업에 필요한 것만 명시한다.

- **소유와 계약**: `.cs`·`.meta`·생성물 파일, CL, 공유 파일·독점 자원, 확정된 함수·RPC·상태 계약.
- **검증**: 타깃 명령·필터·조작·기대값과 관련된 실패·권한·미소유·경계값 반례.
- **사용자 기능**: UI·툴팁·locale·저장 중 이번 작업의 완료 범위.
- **반환**: 실제 변경, 확보한 증거, 미실행 검증, 미완료 하위 작업.

모든 항목을 의무 템플릿으로 만들지 않는다. 작은 동작 하나를 UI·locale별로 기계 분할하지 말고 한 담당자가 완결하며, 독립 동작만 나눈다.

지적 수정을 구현자에게 돌리는 브리프에는 아래를 고정으로 넣는다.

- 지적한 줄과 그 직접 영향만 고친다.
- 바꾼 이름·시그니처·제목·앵커는 저장소 전체에서 모든 참조(분할 클래스의 다른 파일, 문서 참조 포함)를 찾아 함께 맞춘다.
- 지적 위치 밖에서 바꾼 줄은 목록으로 반환한다.
- 줄 끝(CRLF 등)을 바꾸는 일괄 치환 편집을 쓰지 않는다.
- 자기 점검은 이번에 바뀐 줄과 그 줄이 닿는 호출부만 한다. 첫 구현은 변경 함수·블록 전체 또는 문서 전체를 대조한다.

같은 CL이어도 기존 승인 범위와 마일스톤별 검증·receipt를 유지하며, 이미 승인된 마일스톤을 자동 병합하거나 receipt를 공유하지 않는다. 새 계획에서는 목표와 검증이 결합된 소작업을 하나의 마일스톤으로 묶을 수 있지만, 1시간 상한·승인 범위·명확한 완료 조건을 지킨다. medium 구현자가 하위 작업을 나누면 주담당이 전체 파일 소유, 하위 반환, 잔여 작업을 모아 코디네이터에게 보고한다.

## 실행 준비와 공유 자원

`preflight`는 계획 구조·입력·cwd·실행 파일·가드·참조 묶음과 어댑터의 준비 명령을 읽기 전용으로 검사한다.
명령·테스트·readiness를 실행하거나 receipt·로그·잠금 폴더를 만들지 않는다. 기존 pass/fail 판정에 `warnings`와
`executionPolicy`를 덧붙인다. 경고는 실행 경로 선택이나 결과 판정을 바꾸지 않으며, 통과는 실제 검증 통과가 아니다.

코디네이터 직접 실행은 프로젝트 어댑터의 `verify.coordinatorChecks`가 명시적으로 허용한 계획에만 쓴다.
`verify <id> --plan <json> --coordinator`는 계획의 등급과 전체 명령 순서·argv·해석된 cwd가 허용 항목과 정확히 맞지 않거나
정책이 없거나 유효하지 않으면 명령 실행 전에 거부된다. 각 허용 명령은 `reusable`을 명시하고 범위가 좁은 비어 있지 않은
`inputs`와 `outputs: []`를 가져야 한다. 프로젝트 루트 전체를 입력·출력으로 잡거나 readiness·공유 자원·결과 파일 검사를 쓰는
계획은 허용되지 않는다. 설정은 계획의 각 명령을 `{argv, cwd, tools}`로 열거하고 실행 도구·런처 스크립트를 포함해 모든
도구/의존 파일의 현재 SHA-256을 고정한다. extra dependency도 명시할 수 있으며, 해시가 하나라도 다르면 허용되지 않는다.
허용 목록에 없는 실행기, scriptless interpreter·`python -m`·`-c`, 모든 shell 계열 실행기, `.bat`·`.cmd` 래퍼는 verifier 경로에 남는다.
이 경로는 매번 force 실행해 전체 receipt 재사용으로 새 발견을 가리지 않는다. 별도 always-run 설정 없이 `--coordinator`가 이 동작을 고른다.
시간이 짧다는 이유로 실행 경로를 자동 선택하지 않는다.

이 설정과 pinned dependency의 현재 hash는 receipt identity에 포함된다. 정책을 추가·수정하거나 pinned helper가 바뀌면 과거 receipt를
재사용하지 않는다. 설정은 운영자가 신뢰한 계획을 선택하는 정책이다. 모든 숨은 import나 도구의 부작용을 자동으로 찾아 증명하지 않으므로,
읽기 전용·결정론적 검사임을 확인하고 사용하는 모든 의존 파일을 고정해야 한다. 직접 실행에서도 기존 결과·receipt 검사,
독립 의미 리뷰와 사람 승인은 그대로 유지한다.

`verify`는 워크스페이스별 cooperative input lease를 잡고 실행이 끝나면 해제하며 실행 뒤 입력 hash도 다시 확인한다. 등록 목록의 gate는 짧게만 잡고 링크 인덱스 스캔은 해당 워크스페이스의 준비 예약으로 보호한다. 다른 워크스페이스의 gate와 스캔은 공유하지 않는다.
지원되는 Write·Edit·MultiEdit·NotebookEdit·apply_patch와 파악 가능한 shell 쓰기는 도구 사용 전에 lease와 충돌하는지 확인한다.
이것은 OS 전체 파일 잠금이나 프로세스 수명 동안 쓰기 예약이 아니다. 해석할 수 없는 shell 대상·cwd와 미계측 쓰기는 막지 못하므로,
그런 경로가 남으면 별도 입력 동결을 보장하거나 미확인으로 반환한다.

외부 리뷰 명령을 예약·실행할 때는 다음 형식으로 현재 계획 snapshot에 묶는다.

```text
review-run <id> --plan <계획.json> --snapshot <sha256> --purpose <설명> --scope <배열JSON> --findings <배열JSON> [--timeout-seconds 1..3600] -- <argv…>
```

CLI가 현재 계획의 effective `inputs` snapshot을 계산해 `--snapshot`과 다르면 예약이나 실행 전에 거부한다. 요청 동일성은 effective plan,
유닛 브리프·계약, 리뷰 argv, 설정, 해석한 실행 파일·스크립트 지문, 선언한 환경변수와 제한 시간을 포함한다. 이미 실행 중이거나
완료된 같은 요청은 새로 실행하지 않고 기존 작업을 돌려준다. 별도 supervisor가 실행 수명을 소유하고 child PID/start를 추적한다.
부모 CLI가 종료돼도 알려진 child가 끝날 때까지 lease와 작업 예약을 유지한다. `launchPending` 상태가 불명확하거나 자식 상태를
확정할 수 없으면 `needs-recovery`로 보존하며 자동 회수·재실행하지 않는다.
완료 요청의 재사용은 현재 snapshot·도구·설정·계약과 저장 결과·표준 출력·오류의 hash가 여전히 맞을 때만 가능하다.
표준 출력·오류는 각각 제한된 크기로 저장하며 포인터와 잘림 여부를 반환한다. 기본 제한 시간은 600초다.
종료 코드 0은 자식 명령이 끝났다는 뜻일 뿐, finding 없음이나 독립 `clean` 리뷰 판정을 뜻하지 않는다.
이 경로는 공개 `review-run` CLI를 통한 명령 예약에 적용된다. 임의로 분리된 후손 프로세스와 일반 런타임의 native agent/Codex 협업 파견은 자동으로 포착하지 않는다.

공유 자원은 `adapter.verify.resources`의 등급별 이름과 `resourceDir`로 지정한다.
같은 자원을 쓰는 프로젝트·슬롯은 같은 폴더와 이름을 써야 서로 배타 실행된다.
`verify`는 모든 자원 잠금을 얻은 뒤 `readiness` 명령을 실행하고 기존 receipt 재사용 여부를 확인한다.
잠금이나 준비 확인 실패를 통과 기록으로 대체하지 않으며 정상 종료·실패 때 잠금을 해제한다.
선택 등급의 `resources`·`resourceDir`·`readiness` 설정과 준비 명령의 실행 파일·스크립트 지문은 receipt·단계 identity에 포함되며, `review`·`complete`는 현재 `adapter.verify`와 대조해 정책 변경·삭제나 스크립트 변경이 있으면 기존 receipt를 거부한다.
`review`·`complete`는 준비 검사를 실행하지 않으며 에디터 정리 여부 같은 현재 관측값은 identity에 넣지 않는다.
자원 설정이 없으면 기존 실행 방식을 유지한다. 설정 계약은 [어댑터](adapter-schema.md)의 `verify.*`를 따른다.

## 계획

`verify.requiredPreset`을 지정한 프로젝트는 `chef plan presets`에서 필수 이름을 확인한다. `plan save`, `preflight`, `verify`는 필수 프리셋의 입력·명령·결과 조건을 검사한다. 등록된 계획과 `--plan`에 같은 조건을 적용한다. `review`와 `complete`는 현재 어댑터의 정책과 필수 단계의 종료 코드 `0` 증거를 확인한다. 필수 프리셋을 추가·변경·삭제하면 기존 receipt를 폐기하고 현재 정책으로 다시 검증한다.

프로젝트가 정책을 강제하려면 작업자가 수정할 수 없는 개인 어댑터나 보호된 CI 설정에서 필수 프리셋을 제공한다. 검사가 읽는 소스·테스트·도구와 설정을 검증 입력에 지정한다.

기존 계획이나 receipt를 빠르게 확인할 때는 공유 CLI의 `inspect`를 쓴다.

```text
chef inspect --plan <계획.json>
chef inspect --receipt <receipt.json>
```

`--plan`과 `--receipt`는 하나만 지정한다. 출력은 원본을 수정하거나 mission·adapter·ACTIVE를 찾지 않고, `source`·`identity`·`counts`·`steps`·`statusCounts`·`failedSteps`·`failure.repeatCount`·`executionCounts`와 `recorded` 포인터를 요약한다. 목록은 길이를 제한해 표시하고 나머지는 `truncatedFields`로 알린다. 원본 JSON·로그·포인터 대상 파일을 통째로 읽지 않는다. `current_validity`는 항상 `not_checked`이므로 요약만으로 현재 입력·정책·환경의 유효성이나 결과 재사용을 판단하지 않는다. 실제 검증과 재사용 판단은 기존 `preflight`·`verify`가 맡는다.

```json
{
  "grade": "pytest-pass",
  "inputs": ["src", "tests", "pyproject.toml"],
  "environment": {"python": "3.12", "target": "local-test", "revision": "검증 기준 리비전"},
  "commands": [
    {"id": "feature-tests", "argv": ["python", "-m", "pytest", "tests/test_feature.py", "-q"], "cwd": ".", "timeoutSeconds": 600, "reusable": true, "inputs": ["src", "tests/test_feature.py", "tests/conftest.py", "pyproject.toml"], "outputs": []}
  ],
  "results": []
}
```

- `referenceBundle`(선택): 프로젝트 기준 참조 묶음 JSON 경로. `reference snapshot`으로 고정한 같은 파일을 지정한다.
  `preflight`·`verify`는 참조 파일의 누락·변경을 거부한다. 원문이 바뀌면 코디네이터가 승인 범위를 확인하고 다시 고정한다.
- `inputs`: 동작에 영향을 주는 소스·테스트·데이터·설정·도구의 실제 상대 경로. 폴더는 하위 파일과 새 파일·삭제를 함께 감지한다.
  생성 로그·미션 상태 폴더·빌드 출력은 넣지 않는다. 프로젝트 밖 입력은 거부한다.
- `environment`: 실제 대상·런타임·리비전 식별자. 대상 DB·서버·도구 버전이 바뀌면 갱신한다.
  외부 상태를 고정할 수 없는 실기·통합 검증은 `--force`로 다시 실행한다. 파일 해시만으로 외부 상태가 같다고 보지 않는다.
- `environmentKeys`(선택): 검증 결과에 영향을 주는 환경변수 이름 배열. 이 변수들의 값만 런타임 지문에 들어가며, 값이 바뀌거나
  있다가 없어지면 receipt와 단계 재사용이 무효가 된다(예: `["PATH", "SDK_HOME"]`). 선언하지 않은 환경변수는 지문에 넣지 않는다.
  `verify`를 만든 프로세스와 `review`·`complete`를 부르는 프로세스는 `PWD`·세션·에이전트 식별 변수가 서로 다르므로 프로세스 환경 전체를 지문에 쓰지 않는다.
  지문은 실행기 스크립트 내용, 파이썬·플랫폼 버전, 명령별 실행 파일·스크립트 해시, 선언한 환경변수 값으로 이뤄진다.
  지문 방식이 바뀌기 전에 만든 receipt(`runnerVersion` 없음 또는 다름)는 `review`·`complete`에서 거부되고, `verify`는 재사용하지 않고 같은 계획으로 다시 실행한다.
- `commands`: 셸 문자열 대신 argv 배열. 명령은 계획 순서로 실행하고 첫 실패에서 끝낸다.
  명령별 제한 시간은 1~3600초다. 별도 백그라운드 자식을 남기는 명령은 넣지 않는다.
  실패 때 `pause`·키 입력을 기다리는 대화형 래퍼 스크립트는 부르지 않고 실제 실행 파일을 직접 부른다. 실행기는 표준 입력을 닫고(DEVNULL) 실행한다. 입력 대기는 백그라운드 실행을 오래 멈춘다.
  검증 스크립트가 직접 부르는 명령도 같다. 판정 스크립트는 대상을 찾지 못했거나 출력을 해석하지 못하면 통과(0)가 아니라 별도 종료 코드의 판정 불가로 끝내고, 기록에도 판정 불가로 남긴다(예: 상세 출력 없이 돌린 lint의 대상 파일 지적 0건을 통과로 읽지 않는다).
  기존 미션 가드가 막는 submit·sync 등은 검증 실행기에서도 거부한다.
  검증 명령은 변경된 경로와 계약을 실제로 덮어야 한다. 프로젝트 전역 실패는 별도 게이트로 유지하며,
  약한 타깃 검사로 대체하거나 범위를 우회해 통과시키지 않는다.
- 명령의 `reusable: true`는 해당 단계가 같은 입력·계획·환경에서 재사용 가능함을 명시한다. 이때 `outputs` 배열은 필수이며
  순수 검사라 산출물이 없으면 `[]`로 쓴다. 파일을 생성하면 실제 출력 경로를 빠짐없이 지정한다. 생략한 명령은 단계 재사용을 하지 않는다.
  단계 키에는 직전 단계 키가 이어지므로 앞에서 한 단계라도 실제로 실행되면 그 뒤 단계는 모두 다시 실행한다. 재사용되는 것은 처음 실제 실행되는 단계보다 앞에 있고 키가 같은 단계뿐이다. 선언 출력이 달라지면 그 단계와 뒤 단계를 다시 실행한다. 외부 상태·부작용을 고정할 수 없으면 재사용 가능으로 선언하지 않는다.
- 명령의 `inputs`(선택): 계획 `inputs` 안의 경로·글롭. `reusable: true` 단계는 선언한 입력만 재사용 키로 쓰며 그 입력이 그대로면 재사용한다.
  선언하지 않으면 계획 `inputs` 전체가 기준이다. 자주 바뀌지 않는 입력의 단계를 앞에 두면 수정 뒤 재검증이 짧아진다.
  명령이 읽는 모든 파일(설정·conftest·import하는 헬퍼)을 선언한다. 확실하지 않으면 `inputs`를 생략한다(전체 snapshot 기준). `-m`·`-c` 실행은 스크립트가 자동으로 지문에 들어가지 않는다.
  형식은 비어 있지 않은 문자열 배열이다. `*`·`?`·`[`가 있는 항목은 글롭(`*`는 `/` 제외, `**`는 `/` 포함, `?`, `[abc]`, `[!abc]`)으로 프로젝트 기준 `/` 상대 경로의 계획 입력 파일과 맞춘다. `src/*`는 하위 폴더를 포함하지 않으니 `src/**`로 쓴다.
  글롭이 없는 항목은 경로이며 계획 `inputs` 항목과 같거나 그 안의 파일·폴더(폴더는 하위 전체)여야 한다. 역슬래시는 `/`로 바꾸고 앞 `./`는 뗀다. 절대 경로·드라이브 문자·`..`·제어 문자는 거부한다.
  글롭은 Windows에서 대소문자를 구분하지 않고(경로 항목이 실제 파일 대소문자에 맞춰지는 것과 같다) 다른 OS에서는 구분한다.
  각 항목이 계획 입력 파일과 하나 이상 일치하는지는 계획을 쓸 때 `preflight`만 검사하고 아니면 `plan_invalid`로 거부한다. `verify`·`review-start`·`review-scope`는 일치 0건을 허용한다. 수정이 선언한 파일을 모두 지우거나 이름을 바꿔도 같은 계획으로 `verify`할 수 있고, 그 단계의 키가 바뀌어 다시 실행된다. 형식 오류(절대 경로·`..`·계획 `inputs` 밖 경로 등)는 모든 명령에서 거부한다.
  계획 해시(`planHash`)에는 선언한 `inputs` 목록만 들어가고 snapshot 값은 들어가지 않으므로, 수정 뒤 같은 계획으로 `verify`하면 `review-scope` 비교와 diff가 유지된다.
- `results`: 실행 명령이 이번 런에 쓴 JSON 결과를 추가 검사한다. 예:

```json
{
  "path": "Unity/Game/Temp/mission-verify.json",
  "command": 0,
  "equals": {"status": "passed"},
  "positive": ["tests.0.startedCount"],
  "projectField": "projectPath",
  "project": "Unity/Game"
}
```

`editmode-pass`는 프로젝트 경로·passed 상태·양수 실행 수 검사가 필수다.
필터가 여러 런으로 나뉘면 각 런의 실행 수를 모두 positive에 지정한다. 결과를 쓰지 않은 종료 코드 0은 통과가 아니다.
요청한 각 선택자가 실제 카탈로그나 결과에서 해석·선택되고, 요청 범위가 실행됐다는 증거를 확인한다. 직접 실행 목록 또는 프로젝트 실행 계약이 선택자와 실행 결과를 연결하는 근거를 쓴다. 근거가 없거나 부족하면 통과로 판단하지 않고 미확인으로 반환한다.
카탈로그에서 선택된 사실이나 양수의 전체 시작 수만으로는 실제 실행을 입증하지 못한다. 클래스·매개변수화된 선택은 요청된 의미 범위의 실행 근거가 필요하다.
필터의 선택 수와 실제 실행 수는 일반적으로 다르므로 서로 대신 쓰지 않는다.
프로젝트가 결과에 선택·실행 범위를 기록하면 기존 `results[].equals`와 `results[].positive`로 그 필드를 검사한다.
Unity 연결·준비 대기·검증·로그 수집·직접 연 에디터 정리는 어댑터의 한 실행 명령으로 묶는다.
기존 인스턴스는 종료하지 않고 프로젝트 불일치·시간 초과는 실패로 반환한다.
`verify` receipt는 입력 변경을 사후에 감지해 재사용을 무효화할 뿐, 입력 변경을 막는 잠금이 아니다. 같은 단위의 통과 receipt는 최신 입력·계획·환경이 모두 일치할 때만 재사용한다. 외부 상태 변경은 기존 규칙대로 `--force`로 재검증한다.
`results[].command`는 결과를 만든 명령의 0부터 시작하는 인덱스 또는 `commands[].id`다. 계획에 `reusable: true`가 하나라도 있으면 모든 결과에 이 연결을 지정한다.
연결한 결과 경로는 생산 명령의 `outputs` 안에 있어야 한다. 결과 파일과 선언 출력도 유효해야 단계를 재사용하며, 결과 검사는 생략하지 않는다.
`--force`는 모든 단계를 다시 실행한다. 입력 동결·최종 완료 조건·독립 clean 리뷰는 단계 재사용과 별개로 유지한다.

receipt의 `status`는 `pass|fail`, `recordedAt`·`startedAt`·`finishedAt`은 실행 시각이다.
`steps[].status`는 `passed|failed|reused|not_run`, `executionCounts`는 `executed`·`reused` 수를 담는다.
실패는 `failure`의 `category`·`step`·`signature`·`repeatCount`·`previousReceipt`로 원인과 반복을 연결한다.
이전 기록에 구조화 값이 없으면 알 수 없음으로 남기고 문자열이나 현재 파일 시각에서 실행 원인을 추측하지 않는다.

## 한 단위의 흐름

1. `preflight M1` 통과 뒤 `verify M1`을 실행한다. 입력·계획·환경·로그·결과가 그대로면 통과 기록을 재사용하며 바뀐 경우 실행한다.
   실패는 종료 코드 1과 로그·기록 경로를 반환한다. 상태를 알아내려고 같은 검증을 재요청하지 않는다.
   어댑터가 정한 lint·규약 검사 명령은 계획 `commands[]`에 넣어 여기서 돌린다. 통과 전에는 리뷰를 띄우지 않고 그 출력을 리뷰어에게 준다.
   수정 뒤에는 같은 전체 계획으로 `verify`한다. 단계별 `inputs`를 선언한 `reusable` 단계는 바뀐 입력에 닿을 때만 실제로 돈다. 그 receipt로 통과 리뷰(clean·closed-low)를 기록한 뒤 `complete`한다. 좁은 계획으로 재검증하면 `review-scope`의 비교 기준이 끊긴다.
2. 독립 리뷰는 최신 통과 receipt와 직전 리뷰에 묶는다. `chef dispatch M1 --role code-reviewer`로 파견하면 Chef가 실행·수집·검토 기록까지 처리한다. 코디네이터가 결과 전달용 파일이나 job key·세션 ID를 조립하지 않는다. 최신 입력·receipt·계획·직전 리뷰가 바뀌면 새 상태로 파견한다. 검증에 결부되는 리뷰 기록은 짧은 dispatch를 사용한다. 기존 직접 기록 명령은 외부 자동화의 호환 API다.
   `review-start`는 그 시점 snapshot과 텍스트 파일 사본(`verification/<단위>.copies/`, 파일명은 내용 sha256)을 남기며 같은 단위의 다음 `review` 한 번에만 연결된다. 이 계획의 `inputs`가 `review`에 쓰는 receipt의 plan `inputs`와 다르면 `review`가 거부한다.
   리뷰 중 파일이 바뀌면 `verify`를 다시 돌려 새 receipt로 `review`를 기록한다(`review`는 현재 입력이 receipt와 같아야 한다). 이 리뷰에는 `inputChangedDuringReview`가 남고 이 리뷰로는 `complete`가 거부된다.
   바뀐 파일은 다음 라운드 `review-scope` 범위로 재리뷰한 뒤 완료한다.
   첫 라운드는 단위 전체이며 같은 고정 참조 묶음으로 결함·규칙 위반·계약·호출부를 한 번에 대조한다.
   읽지 못한 경로는 검증 공백으로 적고 코디네이터가 그 공백을 같은 라운드 안에서 보강 지시한다.
   재리뷰는 같은 묶음과 `review-scope M1`이 주는 바뀐 파일 목록과 `리뷰 변경 diff: <경로>` 한 줄(최신 리뷰 기록의 사본 기준이며 `review-start`를 썼으면 그 시작 시점 사본이다. 추가는 빈 파일 대비, 삭제는 사본 대비 빈 파일. 바이너리·1 MiB 초과·사본이 없거나 읽을 수 없는 파일은 목록에 남기고 diff 안에 비교 불가 한 줄. 사본은 내용 해시 파일명으로 라운드·`review-start` 사이 같은 내용을 한 번만 저장한다. 기록 한 건이 참조하는 사본 합계는 64 MiB 상한이며 넘는 나머지는 `budget`, 쓰기 실패는 `unwritable`로 건너뛰고 리뷰는 계속한다. 사본 없는 옛 기록이면 목록만. diff 파일 쓰기가 실패하면 목록과 `diff 쓰기 실패: <사유>` 한 줄),
   직전 finding, 그 수정이 영향을 주는 계약과 호출자를 본다. 바뀌지 않은 부분은 실제 결함·규칙·원문 근거가 있는 Medium 이상일 때만 다시 열고 Low는 제안으로 돌린다.
   이전 해소 근거와 미해결·새 지적·회귀를 구분한다. clean 근거는 실제 파일로 받는다.
3. `review M1 --receipt <검증.json> --evidence <리뷰.md> --reviewer <독립 에이전트> --kind unit --status clean`.
   열린 지적이 0건(미해결 포함)이고 제안만 남으면 clean이다. 제안은 루프 안에서 적용하지 않고 보고에 후속 후보로 남겨 사용자 판단에 맡긴다.
   finding이 남으면 `--status findings`로 기록한다. 구현자를 독립 리뷰어라고 기록하지 않는다.
   `--status closed-low`는 독립 재리뷰 없이 Low를 닫는 기록이다. 직전 리뷰가 `findings`(직전이 closed-low·clean·없음이면 거부)이고, 열린 지적이 전부 `severity: low`(severity 없는 항목이 있으면 거부)이며 회귀가 아니고,
   수정이 지적한 줄 범위 안에서 시그니처·계약·공개 동작을 바꾸지 않아야 한다. 같은 구현자가 고친 뒤 코디네이터가 `review-scope`의 diff만 보고
   각 id의 해소를 확인하며, 이번 `--findings-input`은 findings가 비고 `resolvedIds`가 직전 열린 id 전부를 덮는다(예: `{"schema":1,"findings":[],"resolvedIds":["F1"]}`).
   확인 근거는 존재하는 `--evidence` 파일로 남기고 `--findings-count`는 0이거나 생략한다. 기록에 `closedLowIds`가 남는다.
   Medium 이상·회귀·계약 변경·범위를 넘는 수정은 독립 재리뷰로 보내며 closed-low는 연속으로 기록하지 않는다.
   직전 findings 리뷰에 `inputChangedDuringReview`가 있으면 거부한다. 처음 `regression`으로 기록된 id는 이후 라운드에서도 closed-low로 닫을 수 없고, 같은 id의 `severity`를 낮춘 기록도 거부한다.
4. 완료 조건 확인·체크포인트 후 `complete M1 --receipt <검증.json> --review <리뷰.json> --done-evidence <완료 조건 확인 근거>`.
   최신 검증 기록과 최신 clean 또는 closed-low 리뷰 근거가 유효할 때만 ledger·done을 쓰고 현재 상태와 다음 단위를 함께 반환한다.
   이후 리뷰가 있거나 최신 리뷰 포인터가 없으면 이전 통과 리뷰로 완료할 수 없다. 최신 리뷰 snapshot이 최신 검증 receipt snapshot과 다르면 바뀐 파일을 알려 주며 거부한다.
   답이 필요한 `human` 조건은 확인 C에 남긴다. CLI는 사람의 승인·의미 판정을 대신하지 않는다.

기록과 로그는 런마다 별도 파일로 남긴다. `*.latest.json`은 다음 실행·범위 조회용 포인터다.
기존 문자열 ledger는 이력으로 계속 읽되 재사용 가능한 기계 검증 기록으로 취급하지 않는다.
원본 이력을 지우지 않고 `context`가 최신 단위·결정과 원본 위치만 반환한다.

## 리뷰 지적의 연결

`chef dispatch M1 --role reviewer-small --close-low`는 같은 검증 계획의 최신 통과 결과와 직전 리뷰 사이에 해시로 고정한 전체 수정 diff를 사용한다. 직전 지적이 모두 비회귀 Low일 때 실행하며, 응답이 모든 기존 ID를 해소했을 때 `closed-low`가 된다. 지적을 반환한 경우 열린 지적 기록 규칙을 적용한다. 비교할 수 없는 변경이나 다시 확인할 근거가 생기면 별도의 독립 리뷰를 실행한다.

`chef review --status findings --findings-input <JSON|->`은 첫 리뷰부터 열린 지적·제안·해소 확인을 기록한다. 통합 CLI의 각 열린 지적에는 심각도와 `evidence` 경로·위치도 필수다. 표준 입력은 Chef가 근거로 보관한다. `review-open`으로 직전 ID를 읽고 `closed-low`에는 `--resolved-id`를 반복해서 줄 수도 있다.

```json
{
  "schema": 1,
  "findings": [
    {"id": "F1", "kind": "defect", "origin": "new", "severity": "medium", "reason": "발생 조건과 영향, 원인, 파일 및 근거"}
  ],
  "suggestions": [],
  "resolvedIds": []
}
```

`kind`는 `defect|rule_violation`, `origin`은 `new|unresolved|regression`이다. `reason`은 항상 필요하다.
`severity`(선택)는 `critical|high|medium|low`이며 `closed-low`는 열린 지적 전부가 `low`일 때만 쓴다.
`new`는 이전에 없던 id를 쓰고 `relatedId`를 두지 않는다. `unresolved`는 이전 열린 id를 유지한다.
`regression`은 새 id를 쓰며 이미 해소된 이전 id를 `relatedId`로 연결한다. 이전 해소 근거와 재발 이유를 대조한다.
`findings`에는 열린 지적만, `resolvedIds`에는 이번에 해소를 확인한 이전 id만 둔다. 제안은 `suggestions`로 분리한다.
정확한 파일·규칙·원문 근거 없이 제안을 필수 결함으로 올리지 않으며, 제안은 통과를 막지 않는다. 원인·소유·참조가 같은 수정은 담당 작성자에게 묶어 맡긴다.
리뷰 기록은 입력 파일 해시와 이전 리뷰 연결을 함께 보존한다. 기존 수치 전용 기록의 지적 정체성은 알 수 없음으로 취급한다.
3라운드에서 남은 것이 Low뿐이면 코디네이터가 `closed-low`로 닫는다. closed-low 조건이 안 되면 독립 재리뷰를 하거나 사용자에게 묻는다. 3라운드 진단은 findings 기록에만 붙고 통과(clean·closed-low) 기록에는 붙지 않는다.
사용자 질문은 Medium 이상이 남았거나 수정끼리 충돌하거나 같은 지적이 재발할 때, timebox를 넘길 때만 하며
미해결 원인·참조 누락·회귀·남은 판단·수정 및 검증 범위를 담고 품질 기준은 유지한다.
최종 통합 리뷰는 단위 사이 연결·공유 계약·미검토 변경만 보며 상한은 2라운드다.
