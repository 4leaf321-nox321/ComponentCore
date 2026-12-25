# CompCore 운영 배포 가이드

**이 문서는 릴리스 번들 안에 함께 담긴다.** 서버가 tar 하나만 받는 환경이어도
설치하는 자리에서 이것을 볼 수 있어야 한다.

---

## 0. 받아서 옮기고 푼다

번들은 **GitHub Actions 가 태그에서 만든다.** 저장소를 받는 PC 에서는 만들 수
없다 — Apptainer 는 리눅스 전용이다. 받는 것은 만들어진 `tar.gz` 하나다.

```bash
# 받는 PC 에서 — 저장소의 deploy/pc/fetch-release.{bat,sh} 가 최신 버전을 골라 받고 체크섬까지 본다.
./fetch-release.sh                                 # 맥 · 리눅스
#   fetch-release.bat                              # Windows (더블클릭도 된다)

# 손으로 받으면 (Windows PowerShell 의 curl 도 같은 줄로 된다):
curl -LO https://github.com/<소유자>/<저장소>/releases/download/<태그>/<slug>-<태그>.tar.gz
curl -LO https://github.com/<소유자>/<저장소>/releases/download/<태그>/<slug>-<태그>.tar.gz.sha256

scp <slug>-<태그>.tar.gz <계정>@<서버>:~/
```

서버에 붙어서:

```bash
ssh <계정>@<서버>

# **푸는 것보다 먼저 맞춰 본다.** 절반만 받아진 tar 는 푸는 순간에야 드러나고,
# 그때는 이미 배포하려고 서버에 붙어 있는 자리다.
sha256sum -c <slug>-<태그>.tar.gz.sha256    # sha256 파일도 함께 옮겼을 때

tar xzf <slug>-<태그>.tar.gz
cd <slug>-<태그>
ls
#  app.sif  deploy.sh  ha.sh  pg-ha.sh  backup.sh  restore.sh
#  app.service.template  worker.service.template  mcp.service.template
#  backup.service.template  backup.timer.template  cleanup.service.template  cleanup.timer.template
#  sync.service.template  sync.timer.template  metrics.service.template  metrics.timer.template
#  .env.example  BUILD_INFO  README.md  쉬운-설치.md
#  mcp_server/   (Claude 연동 MCP 서버 + 오프라인 설치용 휠)
#  apptainer_debs/  (폐쇄망용 apptainer .deb — prepare 가 먼저 본다)
```

> `/home` 에서 실행이 막히는 서버가 있다(noexec 마운트). 그때는 `/tmp` 에 풀어
> 실행한다 — 설치 **대상** 폴더는 그대로 `/home/<계정>/apps/<slug>` 다.

**번들 하나로 여러 플랫폼(인스턴스)을 설치한다.** 어느 플랫폼인지는 설치할 때 주는
`APP_SLUG` 가 정한다 — DB 이름 · systemd 유닛 · 설치 경로 · 주소 접두어가 전부 거기서 나온다.
`BUILD_INFO` 에는 버전과 **아무것도 안 줬을 때의 기본값**(틀의 이름 · 기본 포트)만 있다.

```bash
# 처음 한 번 — 이름 · 포트 · 확장을 준다. /etc/platform-instances/<slug>.conf 에 남는다
sudo APP_SLUG=compcore APP_NAME="CompCore" APP_PORT=8060 \
  DOE_HOST_DIR=/mnt/share/CompCore ./deploy.sh prepare
sudo APP_SLUG=compcore ./deploy.sh install
# 그다음부터 — 이 서버에 인스턴스가 하나면 APP_SLUG 를 안 줘도 그것이다
sudo ./deploy.sh update
```

> **env 는 `sudo` 뒤에 붙인다** — `sudo APP_NAME=… ./deploy.sh update`. `APP_NAME=… sudo ./deploy.sh`
> 처럼 앞에 두면 우분투 기본 설정(`env_reset`)이 그 값을 **조용히 버린다**(24.04 운영 서버에서
> 확인, 2026-10-05). 스크립트에는 「안 줬다」 로 보여 기억한 값이나 기본값으로 그대로 진행한다.

| 설치 때 주는 것 | 뜻 | 나중에 |
| --- | --- | --- |
| `APP_SLUG` | 기계가 읽는 이름. 소문자·숫자 한 덩어리, 32자 이내 | **바꾸지 않는다** — DB · 쿠키 · 토큰 · 유닛이 다 걸린다 |
| `APP_NAME` · `APP_TAGLINE` | 화면에 보이는 이름 · 한 줄 설명 | `sudo APP_NAME=… ./deploy.sh update` 로 바꿀 수 있다 |
| `APP_PORT` | 앱 포트(MCP 는 +2). 같은 서버의 인스턴스마다 10씩 벌린다 | 바꾸면 메인 서버 조각도 다시 넣어야 한다 |
| `EXTENSIONS` | 이 인스턴스가 켜는 확장 모듈, 쉼표로 | `sudo EXTENSIONS=hub,bom ./deploy.sh update` |

같은 서버에 두 번째 인스턴스는 다른 `APP_SLUG` · `APP_PORT` 로 같은 명령을 한 번 더. 인스턴스가
여럿이면 `update` · `status` 에도 붙인다 — `sudo APP_SLUG=<slug> ./deploy.sh update`(안 붙이면 어느 것인지 묻는다).

### SSH 로만 붙는 서버라면 — 미리 알아 둘 넷

이 스크립트들은 **서버 콘솔 앞에 앉아 있든 SSH 로 붙든 똑같이 돈다.** 다만 원격일
때만 걸리는 것이 넷 있다.

| | |
| --- | --- |
| **`root` 로 바로 ssh 했다면** | 운영 계정을 알 수 없어 멈춘다(`sudo` 를 거치지 않아 `SUDO_USER` 가 없다). `OPERATOR=<계정> ./deploy.sh install` 로 준다 |
| **임시 비밀번호는 한 번만 찍힌다** | 세션이 끊기면 잃는다. `sudo ./deploy.sh install 2>&1 \| tee ~/install-<태그>.log` 로 받아 둔다 |
| **`reset` 은 되묻는다** | `ssh <서버> 'sudo ./deploy.sh reset'` 은 TTY 가 없어 그 물음에서 실패한다. `ssh -t` 로 붙는다 |
| **`prepare` 는 apt 를 쓴다** | 서버가 우분투 저장소(또는 사내 미러)에 닿아야 한다. apptainer 는 번들에 동봉한 `.deb` 로 깔리므로 PPA 에 닿을 필요는 없다. 그래도 못 깔면 `prepare` 가 DB·폴더까지 만든 뒤 **무엇을 먼저 깔지 말하고 멈춘다** — 해결 뒤 `prepare` 를 다시 돌린다(앞 단계는 멱등하다) |

번들 전체를 한 줄로 밀어 넣는 것도 된다:

```bash
scp <slug>-<태그>.tar.gz <계정>@<서버>:~/ && \
  ssh -t <계정>@<서버> "tar xzf <slug>-<태그>.tar.gz && cd <slug>-<태그> && sudo ./deploy.sh"
```

인자 없는 `./deploy.sh` 는 **설치된 흔적을 보고 스스로 고른다** — 처음이면
`install`, 있으면 `update`. **처음이고 리눅스가 낯설면 `sudo ./deploy.sh setup`** — 물어보며
전부 한다([쉬운-설치.md](쉬운-설치.md)).

---

## 1. (최초 1회) 서버 준비

```bash
sudo ./deploy.sh prepare
```

apt 패키지(postgresql·python3-venv), **apptainer**, DB 역할과 데이터베이스, 설치 폴더를 만든다.
**멱등하다** — 다시 돌려도 이미 있는 것은 건드리지 않는다.

**apptainer 는 우분투 기본 저장소에 없다.** 그래서 `prepare` 는 이 순서로 찾는다:

1. 이미 깔려 있으면 그대로 쓴다.
2. **번들에 동봉한 `.deb`**(`apptainer_debs/` — 빌드가 받아 넣는다)가 있으면 그것을 깐다. **폐쇄망은 여기서 끝난다.**
3. 닿는 저장소(사내 미러 등)에 있으면 거기서 받는다.
4. 우분투면 **공식 PPA(`ppa:apptainer/ppa`)를 더해** 받는다 — CI 가 번들을 만들 때 쓰는 것과 같은 곳이다.

2 가 없는 옛 번들(v0.4.4 이전)이고 PPA 에도 닿지 않는 서버라면 `prepare` 가 **DB·폴더까지 만든 뒤** 멈추고
할 일을 말한다. 새 번들을 쓰거나, 닿는 PC 에서 `.deb` 를 받아 옮겨 깔고 다시 돌린다:

```bash
# 닿는 PC 에서: https://github.com/apptainer/apptainer/releases 의 amd64 .deb 를 받아
scp apptainer_*.deb <계정>@<서버>:~/

# 서버에서
sudo apt install ./apptainer_*.deb
sudo ./deploy.sh prepare      # 앞 단계는 이미 서 있어 건너뛴다
```

우분투가 아니면 PPA 를 쓸 수 없다 — https://apptainer.org/docs/admin/main/installation.html 대로
먼저 깔고 `prepare` 를 돌린다.

---

## 2. 설치

```bash
sudo ./deploy.sh install
```

하는 일:

1. `~/apps/<slug>/{filestore,logs}` 생성 (공용 스토리지 `DATA_DIR` 를 주면 작업물 · `.env` · 백업은 거기 — 「8. 이중화」)
   그리고 `DOE_HOST_DIR` 을 줬으면 실험계획 공유 폴더도 — 「5c」
2. `.env` 생성 — **JWT 비밀키를 난수로 만들고 DB 비밀번호를 돌린다**
   (이미 있으면 손대지 않는다. 덮으면 전원이 다시 로그인한다)
3. `app.sif` 배치
4. 마이그레이션 → 설치 시드 → 판마다의 업데이트 안내를 공지 **초안**으로(아래 「갱신」)
5. systemd 유닛 렌더 → `enable` → `start`
6. `/api/health` 확인
7. MCP 서버 설치(별도 venv + `<slug>-mcp` 유닛) — 아래 「MCP 서버」. 실패해도
   백엔드 배포는 그대로다

> 관리자 **임시 비밀번호가 화면에 한 번만** 찍힌다. 받아 적어 전달한다.
> 첫 로그인에서 변경이 강제된다.
>
> **SSH 로 붙어 있다면** 세션이 끊기는 것만으로 잃는다. 그때는 되찾을 길이
> `reset`(파괴적)뿐이다 — 그 계정이 유일한 관리자이기 때문이다.
> `sudo ./deploy.sh install 2>&1 | tee ~/install.log` 로 받아 두고, 전달한 뒤 지운다.

확인:

```bash
curl http://127.0.0.1:<포트>/api/health
sudo journalctl -u <slug> -f
```

---

## 3. 갱신

```bash
# 새 번들을 풀고 그 안에서
sudo ./deploy.sh update
```

**스크립트도 새 번들의 것을 쓴다** — 옛 `deploy.sh` 로 새 SIF 를 깔면 그 릴리스가
기대하는 단계가 통째로 안 돌고, 안 돌았다는 사실은 아무 데도 안 적힌다. 번들
안에서 실행하면 저절로 그렇게 된다.

**판마다의 업데이트 안내가 공지 초안으로 들어온다**(공지가 생긴 판부터, `scripts/import_notices.py`).
관리자로 로그인해 **지원 › 공지**에서 읽고, 고칠 것은 고친 뒤 「초안 모두 발행」 을 누른다 —
그때부터 모든 사용자에게 보이고 사이드바에 안 읽은 수가 선다. 처음 깔린 서버에는 지난 판의
안내가 한꺼번에(수십 건) 들어오며, 그 판의 날짜 순으로 선다. 넣은 안내는 다시 넣지 않으므로
지운 초안이 다음 갱신에 되살아나지 않는다. 이 단계가 실패해도 갱신은 계속된다(경고만 찍는다).

**갱신은 서비스를 내린 채 끝나지 않는다**(2026-12-08, SP 의 것을 들였다):

- **내리기 전에 본다** — 깔린 판보다 옛 번들이면 멈춘다(옛 번들 폴더에서 친 것 — 정말 내리려면
  `sudo ALLOW_DOWNGRADE=1 ./deploy.sh update`). 새 SIF 를 옆(`app.sif.new`)에 놓고 그 이미지가 지금
  DB 를 아는지 본다. 여기서 멈추면 서비스는 그대로 돈다.
- **타이머를 잠시 멈춘다** — 동기화 · 지표 · 백업 · 청소. 마이그레이션이 있는 판이면 지금 도는 것(밤
  백업의 pg_dump 등)이 끝나기를 기다린 뒤 내린다(`UPDATE_WAIT_SECONDS`, 기본 300초 — 안 끝나면
  내리기 전에 멈춘다). 멈춘 타이머는 끝나는 모든 길(성공 · 실패 · Ctrl-C · ssh 끊김)에서 되살린다.
- **마이그레이션은 잠금을 60초만 기다린다**(`MIGRATION_LOCK_TIMEOUT`) — 다른 접속이 표를 쥐고 있으면
  실패하고 아래처럼 되돌린다. 쥔 것이 끝난 뒤 다시 치면 된다.
- **준비됨(`/api/health/ready` — DB 에 닿고 마이그레이션이 맞다)이 설 때까지 기다린다**
  (`UPDATE_READY_SECONDS`, 기본 120초). 그 전에 실패하면(기동하다 죽음 · 503 · 끊김) 직전 판으로
  되돌리고 다시 켠 뒤 0 이 아닌 값으로 끝난다. 「[OK] 갱신 완료」 는 준비됨을 본 뒤에만 찍힌다.

직전 이미지는 `app.sif.prev` 로 남는다(같은 판을 다시 깔면 그 앞 판을 덮지 않는다). 손으로 롤백:

```bash
sudo systemctl stop <slug>
sudo mv ~/apps/<slug>/app.sif.prev ~/apps/<slug>/app.sif
sudo systemctl start <slug>
```

**파일만 되돌아간다 — 마이그레이션은 취소되지 않는다.** 파괴적 마이그레이션
(컬럼 삭제·이름 변경)을 적용했다면 DB 는 백업에서 따로 복구해야 한다.

---

## 4. 백업

```bash
./backup.sh -i ~/apps/<slug> -o ~/backup/<slug>
```

**DB 와 작업물(STEP · glTF)을 같은 시각에 함께 받는다.** 둘 중 하나만 받으면 복구되지 않는다.
실험계획의 공유 폴더는 여기 안 담긴다(「5c」).

매일 받게 하려면 systemd 타이머로 건다 — `deploy.sh` 가 백업 폴더를 알면(`DATA_DIR`, 또는
`sudo BACKUP_HOST_DIR=<폴더> ./deploy.sh update`) `<slug>-backup.timer` 를 스스로 건다(매일 03:00,
이중화의 대기 서버는 03:30 — 그날 것이 이미 있으면 건너뛴다). 손으로 걸려면 `backup.sh` 머리말에
유닛 예시가 있다. 두 서버가 같은 백업 폴더를 쓰면 폴더의 잠금 파일(`.backup.lock`)로 한 곳씩 받는다 —
다른 곳이 받는 중이면 끝나기를 기다렸다가(`LOCK_WAIT_SECONDS`, 기본 6시간) 그날 것이 생겼으면 건너뛰고
아니면 이어서 받는다. 잠금을 받지 않는 저장소(lockd 가 막힌 NFSv3 · CIFS 등)면 「경고: 백업 폴더를
잠그지 못했습니다」 를 남기고 잠그지 않고 받는다. 받다 만 덤프(`.part`)는 이름의 시각이
`STALE_PART_HOURS`(기본 12시간) 지난 것만 지운다. **앱 프로세스에 넣지 않는다** — 앱이 죽은 날 백업도 조용히 죽는다.

그리고 `.env` 에 적어 둔다:

```
BACKUP_DIR=/home/<계정>/backup/<slug>
```

적어 두면 앱이 마지막 덤프 시각을 읽어 **36시간이 넘으면 홈의 「남은 일」 에
올린다.** 안 적으면 백업이 멈춘 것을 **복구가 필요한 날**에야 알게 된다.

작업물 미러는 원본에서 사라진 파일을 **바로 지우지 않는다** — 그날의 `filestore-deleted/<날짜>/`
로 옮겨 14일 둔다(`KEEP_DELETED_DAYS`). 몇 개만 되살릴 때는
`rsync -a ~/backup/<slug>/filestore-deleted/<날짜>/ <작업물 폴더>/`. 한 번에 미러의 절반 넘게(그리고
100개 넘게) 지우게 되면 그날은 지우지 않고 `LAST_BACKUP.txt` 와 로그에 「경고」 를 남긴다 — 원본이
비었거나 다른 곳을 가리키는지 보고, 정말 지운 것이면 한 번만 `ALLOW_MASS_DELETE=1` 로 돌린다.

### 한 번은 실제로 복구해 본다

```bash
sudo ./restore.sh -b ~/backup/<slug> -d <slug>_restore_check
```

받아만 두고 복구를 해 본 적이 없는 백업은 백업이 아니다. `restore.sh` 는 되돌린 뒤
**DB 가 가리키는 파일이 실제로 있는지 세어 본다** — 하나라도 없으면 거기서 멈춘다.

**DB 가 있는 서버에서 sudo 로** 돌린다 — DB 만들기 · 이름 바꾸기는 그 서버의 postgres 계정이 한다
(앱 계정에는 DB 를 만들 권한을 주지 않는다). 실제로 운영을 되돌릴 때(`-d <slug> -f`)는 앱 · 워커 ·
MCP 를 먼저 멈춘다 — 접속이 남아 있으면 아무것도 바꾸지 않고 누가 붙었는지 적고 멈춘다:

```bash
sudo systemctl stop <slug> <slug>-worker <slug>-mcp
sudo ./restore.sh -b ~/backup/<slug> -d <slug> -F <작업물 폴더> -f
```

덤프를 먼저 읽어 보고 → 임시 DB(`<slug>__restoring`, 지금 DB 와 같은 정렬)에 풀어 오류 · 마이그레이션
판을 본 뒤에야 → 이름을 바꾼다. 지금 DB 는 지우지 않고 `<slug>__before_restore_<시각>` 으로 남긴다 —
앱을 띄워 확인한 뒤 끝에 적힌 `dropdb` 로 지운다. 작업물은 백업의 것을 더하고 덮을 뿐 백업 뒤에 올린
파일은 지우지 않는다. 비어 있지 않은 작업물 폴더로 되돌리려면 `-f` 가 있어야 한다.

---

## 5. 초기화 (파괴적)

```bash
sudo ./deploy.sh reset
```

DB 를 지우고 다시 만들며 작업물도 지운다. `.env`·DB 역할·systemd 유닛은 남는다.
**DB 이름을 그대로 입력해야 진행된다.**

되묻는 자리가 있으므로 **원격에서는 `ssh -t`** 로 붙는다. 아니면 그 물음에서
읽기가 실패하고, 아무것도 안 지운 채 오류로 끝난다.

---

## 5b. MCP 서버 (AI 연동 — Claude · Gemini · Codex, 선택)

`deploy.sh install`/`update` 가 **MCP 서버까지 자동 설치**한다 — 별도 venv 생성 + (번들에
동봉된 휠로) **오프라인 pip 설치** + `<slug>-mcp` systemd 서비스 기동까지. 사용자는 Claude
Code · Claude Desktop · Gemini CLI 에서 **부품을 그리고 지그를 만들고 실험계획을 돌릴 수 있다**
(도구 40여 개 — 도면 · 그림 · 치수 재기 · 지그 생성 · 조립 · DOE · 등록).

- **상태**: `sudo systemctl status <slug>-mcp` / 로그 `journalctl -u <slug>-mcp -f`
  (`sudo ./deploy.sh status` 도 함께 보여 준다)
- **끄기**: `sudo MCP_ENABLED=0 ./deploy.sh update` (유닛은 별도 `systemctl disable --now <slug>-mcp`)
- **포트**: `BUILD_INFO` 의 `mcp_port` — **앱 포트 +2** (운영 +0 · 개발 +1 다음 자리).
  바꾸려면 `sudo MCP_PORT=<포트> ./deploy.sh update`.
- **외부 노출**: 기본 `127.0.0.1` (로컬만). 사내망에 열려면 **한 번만**
  `sudo MCP_HOST=0.0.0.0 ./deploy.sh update` — 이후 `./deploy.sh update` 는 설치된 유닛에서
  값을 읽어 **자동으로 유지**하므로 매번 다시 붙일 필요 없다(되돌릴 땐 그때만 `MCP_HOST=127.0.0.1 …`).
  외부망이면 nginx 리버스프록시(TLS) 권장. 백엔드가 다른 주소면 `MCP_API_BASE=http://127.0.0.1:<포트>`.
- **Host 보호**: 비-localhost 로 열면 server.py 가 DNS rebinding 보호를 자동으로 끈다(사내망 가정).
  더 단단히 하려면 `MCP_ALLOWED_HOSTS="<서버호스트>:<mcp포트>,<서버IP>:<mcp포트>"` (또는 nginx 도메인) 지정 —
  이 값도 유닛에 저장돼 자동 유지된다. (지정한 Host 만 허용, 나머지는 421 차단)
- **사용자 등록(각자)** — 화면의 **「내 정보」 에서 토큰을 발급하면 그 자리에 도구별 등록
  방법이 토큰까지 채워져 나온다**(Claude Code · Claude Desktop · Gemini CLI · Codex CLI ·
  스크립트). 운영자가 따로 안내할 것이 없다. 명령만 보면:
  ```bash
  claude mcp add --transport http <slug> http://<서버>:<mcp포트>/mcp \
    --header "Authorization: Bearer <내 토큰>"
  ```
  → 인증은 **사용자별 토큰**이 그대로 백엔드로 전달돼 그 토큰의 범위로 동작한다.
- **화면이 안내하는 주소를 맞춘다.** 「내 정보」 는 기본적으로 *접속한 호스트 + (앱 포트 + 2)* 로
  등록 명령을 만든다. 프록시 뒤라 사용자가 다른 주소로 들어오면 `.env` 에
  `MCP_PUBLIC_URL=http://<서버>:<mcp포트>/mcp` 를 적는다(앱 재시작).
- **오프라인 휠이 없던 빌드**라면 MCP 만 설치가 건너뛰어진다(백엔드는 정상). 그땐 호스트에서
  `cd <INSTALL_DIR>/mcp_server && ./venv/bin/pip install -r requirements.txt` 후 서비스 재기동.

---

## 5b-2. 작업 워커 — **형상을 만드는 것이 여기다**

`deploy.sh install`/`update` 가 `<slug>-worker.service` 를 함께 설치한다. 도면을 저장하면 **형상
평가**가, 「부품에서 지그 생성」 이 **지그 생성**이, 실험계획이 **설계점 수십 벌**이 전부 작업이
되고 이 워커가 집어 돌린다 — 앱과 **같은 SIF · 같은 .env**, `python -m app.worker`.

- **없으면 모든 것이 「대기」 다.** 도면을 저장해도 3D 가 안 나오고, 지그 생성도 안 끝난다.
  `sudo systemctl status <slug>-worker` / 로그 `journalctl -u <slug>-worker -f`.
- **CPU 를 쓴다.** 형상 하나를 만드는 데 수백 ms ~ 수 초, 실험계획은 설계점 수만큼 곱해진다.
  200 점짜리 DOE 하나가 워커를 몇 분에서 수십 분 잡는다 — 그동안 다른 작업은 줄을 선다.
- **이중화면 A · B 에 하나씩 뜬다.** 같은 작업을 두 번 안 집는다(DB 의 `SKIP LOCKED`). 한 대가
  죽으면 그 대가 하던 작업은 5분 뒤 다른 대가 되살린다.
- **형상 색인** — 형상으로 검색(목록의 「형상」 필터 · MCP `find_by_shape`)은 워커가 버전을
  평가할 때 적는 색인을 본다. v0.6 전에 만든 버전에는 색인이 없으니, 갱신한 뒤 한 번 서버 화면
  「형상 색인 → 형상 색인 생성」 을 누른다(남긴 STEP 을 열어 채운다 — 수백 개면 몇 분).
- **판금 굽힘 점검(v0.8.1 이후)** — v0.8.1 부터 판금의 굽힘 반지름은 두께 방향과 상관없이 **안쪽**
  반지름이다. 두께를 굽힘 안쪽에 붙인 판금은 다시 평가하면 굽힘 안쪽이 커지고(바깥 치수는 그대로),
  짧은 구간 사이의 굽힘은 생성되지 않을 수 있다. 갱신한 뒤 서버 화면 「판금 굽힘 점검 → 점검」 으로
  해당 작업 · 부품 · 템플릿 · DOE 와 작성자를 보고 알린다(도면은 바꾸지 않는다 — 보기만 한다).
- **검색 색인(v0.7, 마이그레이션 0028)** — 목록의 검색(이름 · 설명 · 태그)이 타는 `pg_trgm` 색인을
  `update` 가 만든다. `deploy.sh` 는 DB 를 앱 계정 소유로 만들므로 확장도 저절로 생긴다. 직접 만든
  DB 라 앱 계정에 `CREATE` 권한이 없으면 색인 없이 지나간다(검색 답은 같고 느릴 뿐, 로그에 경고).
  그때는 `sudo -u postgres psql -d <DB> -c 'CREATE EXTENSION pg_trgm'` 뒤 컨테이너 안에서
  `alembic downgrade 0027_doe_outputs && alembic upgrade head` 로 그 판만 다시 올린다.
- `update` 는 앱과 워커를 함께 멈춘다(하던 작업은 최대 2분 기다린다) — 옛 코드가 새 마이그레이션
  위에서 작업을 집으면 안 된다. **DOE 가 도는 중에 갱신하면** 그 스터디는 중간에서 끊기고, 다시
  만들어야 한다(만들어진 점까지는 폴더에 남는다).

## 5c. 실험계획(DOE)의 공유 폴더 — **이 플랫폼만의 것**

실험계획은 설계점마다 STEP 과 `manifest.csv` 를 **공유 폴더**에 쏟는다. 해석(ANSYS)을 도는 쪽이
그 폴더를 그대로 읽는다 — 그래서 이 폴더는 앱의 자료가 아니라 **두 시스템이 함께 쓰는 자리**다.

```bash
# 처음 정할 때(또는 바꿀 때) — 폴더는 미리 마운트돼 있어야 한다
sudo DOE_HOST_DIR=/mnt/share/CompCore ./deploy.sh update
sudo ./deploy.sh status          # 「실험계획 공유 폴더」 에 쓰기 되는지 나온다
```

- 유닛이 이 폴더를 컨테이너의 `/data/doe-export` 에 걸고, `.env` 의 `DOE_EXPORT_ROOT` 가 그것을
  가리킨다. **앱과 워커 둘 다** 건다(앱은 만들기 전에 쓸 수 있는지 보고, 실제로 쓰는 것은 워커다).
- **설치 뒤에 정하거나 바꿔도 된다.** `update` 가 유닛의 bind 와 함께 `.env` 의 `DOE_EXPORT_ROOT` 도
  `/data/doe-export` 로 맞추고(다른 줄은 건드리지 않는다), 끝에 쓰기를 확인한다. 한 번 준 경로는
  `/etc/platform-instances/<slug>.conf` 가 기억하므로 다음 `update` 에는 다시 안 줘도 된다.
  v0.9.0 까지의 번들은 `.env` 를 맞추지 않았다 — 그 번들로 할 때는 `.env` 에 `DOE_EXPORT_ROOT=/data/doe-export`
  를 손으로 넣고 `update` 한다(안 넣으면 bind 는 걸리는데 「보내기」 가 실패한다).
- **안 정해도 DOE 는 만들어진다.** 설계점 STEP 은 서버 보관 폴더에 쌓이고, 막히는 것은 해석으로
  **「내보내기」** 하나다 — 그때 「공유 폴더에 쓸 수 없습니다」 로 거절한다. 조용히 컨테이너 안에
  쓰지 않기 때문이다(그러면 이미지를 바꾸는 날 결과가 통째로 사라진다). 폴더를 나중에 정하면
  **이미 만들어 둔 것도 그대로 내보낼 수 있다** — 원본이 보관 폴더에 있다.
- 네트워크 마운트(CIFS·NFS)면 **운영 계정이 쓸 수 있어야** 한다. `chown` 이 안 먹는 마운트가
  흔하므로 `uid=`/`gid=` 옵션으로 맞춘다. `deploy.sh install`/`status` 가 실제로 써 보고 말해 준다.
- 화면에는 윈도우 경로로 보인다(`/mnt/f/...` → `F:\...`). 해석 쪽이 윈도우면 그대로 열린다.
### 폴더는 둘이고, 둘 다 **수명이 있다**

| | 어디 | 누가 읽나 | 기본 기한 |
| --- | --- | --- | --- |
| 서버 보관 폴더 | `filestore/doe/<이름>-<id8>/` | CompCore(다운로드 · 「내보내기」 의 복사원) | **180일** |
| 공유 폴더 | 위에서 정한 자리 | 해석 플랫폼 | **30일**(「다 읽었다」 면 즉시) |

`<slug>-cleanup.timer` 가 매일 04:10(대기 서버는 04:40)에 지난 것을 치운다. 백업이 끝난 뒤다 —
지워질 폴더도 그날 백업에는 한 번 들어가게.

**지우는 것은 파일뿐이다.** 스터디 · 설계점 · 레시피 스냅샷은 DB 에 남으므로 화면은 그대로
뜨고(표는 DB 에서, 3D 는 도면에서 다시 만든다), 스터디 화면의 **「재생성」** 을 누르면
같은 파일이 다시 선다. 공유 폴더 청소가 먼저 돌고, 아직 해석에 나가 있는 스터디의 서버 보관
폴더는 건드리지 않는다.

```bash
# 무엇이 지워질지 먼저 본다 — 지우지는 않는다
sudo -u <운영계정> apptainer exec --bind <env>:/opt/app/backend/.env:ro \
  --bind <filestore>:/data/filestore <설치폴더>/app.sif \
  sh -c 'cd /opt/app/backend && /opt/app/venv/bin/python scripts/cleanup_doe_exports.py --dry-run'

sudo systemctl start <slug>-cleanup     # 지금 한 번 돌린다
sudo ./deploy.sh status                 # 다음 차례가 언제인지
```

기한은 **화면(관리 › 서버 › 설정)** 에서 바꾼다 — `DOE_EXPORT_TTL_DAYS` · `DOE_LOCAL_TTL_DAYS`
는 그 기본값일 뿐이다. **0 이면 자동 삭제를 안 한다.** 남겨야 할 스터디가 있으면 그 스터디에서
**「영구보관」** 을 켠다 — 두 폴더 모두에 걸리고, 기한보다 세다.

- **백업 대상이 아니다.** 주인이 따로 있고, 안의 STEP 은 도면과 설계점에서 다시 만들 수 있다.
- 한 번에 만드는 설계점 · LHS 표본 수의 상한은 **화면(관리 › 서버 › 설정)** 에서 바꾼다.
  `.env` 의 `DOE_MAX_POINTS` · `DOE_MAX_SAMPLES` 는 그 기본값일 뿐이다.
- **워커가 살아 있나**는 화면(관리 › 서버 › 워커)에서 본다 — 워커마다 마지막 신호 · 하는 일과
  대기 줄. 신호가 2분 넘게 끊긴 워커는 「응답 없음」 이고, 잡고 있던 작업은 다른 워커가
  되살린다. 「실행 중인 워커가 없어 작업 N개가 대기 중입니다」 가 뜨면 `<slug>-worker` 서비스를 본다.
- 설계점 형상은 **여러 프로세스가 나눠 만든다**(`DOE_WORKERS`, 0 이면 코어 수에 맞춰 넷까지).
  프로세스마다 build123d 한 벌(수백 MB)이 들므로 메모리가 작은 서버는 `.env` 에서 1~2 로 둔다.
- 같은 자리에서 **화면이 한 번에 보여 주는 수**도 바꾼다: 형상 보기(중첩 보기 · 병렬 보기)에 올리는
  형상 수(`DOE_GALLERY_MAX`, 기본 24)와 목록의 페이지당 행 수(`LIST_PAGE_SIZE`, 기본 20).
  형상 쪽은 브라우저가 그리는 양이라 크게 잡으면 사용자 쪽이 느려진다.

### 저장된 접촉 점검 — v0.31.1 로 올린 뒤 한 번

v0.26.0 ~ v0.31.0 의 「미정의 접촉을 본딩으로 생성」 은 구멍이 난 면 · 딴 바디와 자리가 같은
면(판 구멍 ↔ 볼트 몸통)에서 **딴 면을 가리키는 본딩**을 저장할 수 있었다. 저장된 규칙은 다시
내보내도 그대로이므로, 올린 뒤 한 번 훑는다(읽기만 한다 · 조건 수에 따라 몇 분).

```bash
sudo -u <운영계정> apptainer exec --bind <env>:/opt/app/backend/.env:ro \
  --bind <filestore>:/data/filestore <설치폴더>/app.sif \
  sh -c 'cd /opt/app/backend && /opt/app/venv/bin/python scripts/check_contacts.py'
```

나온 줄(작업 · 부품 · 지그 · DOE 이름과 접촉 이름)은 그 주인에게 알려 해석 조건 화면에서 두 선택
그룹을 다시 고르게 한다. 그 DOE 로 이미 해석했다면 결과를 쓰지 않는다. 없으면
「면 그룹이 잘못 걸린 접촉이 없습니다」 로 끝난다.

- **다시 낼 DOE 고르기** — 끝에 `--doe` 를 붙이면 DOE 스터디만 본다(v0.31.2 부터). DOE 줄에는
  스터디 id(폴더의 `study.json` 의 `id`)와 만든 날 · 공유 폴더로 보낸 날이 붙는다 — 해석 쪽
  (SimEngBay)에 넘겨 그 폴더의 결과를 가린다.
- **DOE 는 조건의 스냅샷이다.** 「재생성」 은 같은 (틀린) 규칙으로 다시 만든다. 대상 작업의 해석
  조건을 고친 뒤 그 DOE 의 「설정 변경 후 새 DOE 생성」 으로 새로 만든다(새 스터디 id).

### 해석 쪽 능력표 — SimEngBay 가 받는 것으로 거르기(v0.33.0 부터)

해석 조건의 케이스에 **대상 솔버**(CalculiX · Ansys)를 정하면, 저장과 DOE 생성 때 그 솔버가 받지
않는 해석 · 항목을 막는다. 표는 SimEngBay 가 낸다(`/api/simulations/capabilities`, v0.36.0 부터).
CompCore 는 관리자가 받아 둔 **복사본**으로 거르므로 SimEngBay 가 꺼져 있어도 저장은 된다.

1. SimEngBay 에서 CompCore 전용 계정으로 **범위 `read`** 의 PAT 를 만든다(만료 1년쯤).
2. `.env` 에 `SIMENGBAY_BASE_URL`(접두어까지 — `https://<호스트>/simengbay`) · `SIMENGBAY_TOKEN` 을
   넣고 `sudo ./deploy.sh restart`.
3. 시스템 관리자로 「서버」 화면의 「해석 쪽 능력표」 에서 **갱신**. 솔버 · 판 · 받는 해석이 보이면 끝.

**그 뒤로는 저절로 받는다**(2026-12-11 부터) — 작업 워커가 `CAPABILITIES_REFRESH_HOURS`(기본 24시간,
0 이면 끔)마다 받는다. SimEngBay 를 올린 뒤 하루 안에 새 해석 · 항목이 열리고, 바로 쓰려면 위의
**갱신**을 누른다. **받는 종류가 바뀌었을 때만** 시스템 관리자에게 무엇이 열리고 닫혔는지 알린다(판
번호만 바뀐 것은 조용히). 못 받으면 한 시간 뒤 다시 해 보고, 사흘 넘게 이어지면 하루 한 번 알린다.
화면의 「마지막 갱신」 옆에 저절로 · 손으로가, 「저절로 받기」 줄에 다음 차례가 보인다. 이중화로 워커가
둘이어도 한 번만 받는다.

갱신이 실패하면 화면이 고칠 것을 말한다 — 401 은 토큰이 틀림 · 만료 · 폐기이거나 토큰 주인 계정이
막힌 것(토큰을 바꿔도 안 되면 SimEngBay 관리자에게 계정을), 403 은 읽기 범위가 없는 것(다시 발급),
404 는 주소의 접두어가 빠졌거나 SimEngBay 가 옛 판인 것. 실패해도 있던 복사본은 그대로다. 저절로
받기가 실패한 까닭도 같은 말로 화면 · 알림에 나온다.

---

## 5d. 규격 부품 옮기기 — 개발 PC 에서 그린 것을 운영으로

지그 생성기가 쓰는 규격 부품(받침 · 위치 핀 · 토글 클램프)은 개발 PC 에서 그리고 사양을 붙인 뒤
**묶음 파일**(JSON 하나)로 옮긴다. 서버 명령은 없다 — 둘 다 화면에서, **시스템 관리자** 계정으로.

1. 개발 PC: 「부품」 → 「규격 부품」 필터 → 옮길 것을 체크 → 선택 막대의 「규격 부품 내보내기」
   → `규격부품-YYYYMMDD-HHMM.json` 이 받아진다.
2. 운영 서버: 「부품」 → 「규격 부품 가져오기」 → 그 파일 선택 → **미리 보기**(새 부품 · 새 버전 ·
   사양 수정 · 변경 없음 · 건너뜀)를 보고 「가져오기」.

- **품번으로 짝짓는다.** 운영에 같은 품번이 있으면 새 부품을 만들지 않고, 형상이 바뀌었으면 새
  버전, 사양만 바뀌었으면 사양만 고친다. 같은 파일을 두 번 가져와도 두 벌이 생기지 않는다.
- 운영에서 옮겨 둔 폴더 · 바꾼 이름은 다시 가져와도 그대로다(새로 만들 때만 묶음의 것을 쓴다).
- 「건너뜀」 은 사양 칸이 비었거나 형상이 기준(바닥 중심 원점 · 패드 자리)을 어긴 것이다 — 줄에
  까닭이 적힌다. 개발 PC 에서 고쳐 다시 내보낸다.
- 가져온 버전의 3D 는 작업 워커가 만든다(5b-2). 워커가 멈춰 있으면 부품 화면에 3D 가 안 뜬다.
- 이미 만든 지그는 그때의 버전을 가리키므로 가져오기로 바뀌지 않는다. 새로 만드는 지그부터 새
  버전 · 사양을 쓴다.

---

## 5e. 기준정보(온톨로지) — 데이터 소스 동기화 · 지표 타이머

StandardPlatform 에서 들인 온톨로지(ADR 0008)가 주기로 도는 일은 둘이고, `install` · `update` 가
타이머로 건다. 둘 다 **「차례가 된 것」 을 데이터 작업으로 넣기만 하고** 돌리는 것은 작업 워커다
(5b-2) — 그래서 진행 · 실패 이유는 화면의 「데이터 작업」 에서 본다.

| 타이머 | 언제 | 하는 일 |
| --- | --- | --- |
| `<slug>-sync.timer` | 5분마다 | `scripts/sync_datasources.py --due` — 간격(관리 › 데이터 소스에서 소스마다 정함)이 지난 소스를 동기화한다. SP 코어(`sp_core`) 받기도 이것이다 |
| `<slug>-metrics.timer` | 매시 30분 | `scripts/recompute_metrics.py --due` — 주기가 지난 지표를 다시 센다. 「매일 밤 · N일마다 밤」 지표는 `.env` 의 `METRICS_NIGHT_HOUR`(기본 2, 서버 현지 시각)에만 |

소스 · 지표가 없으면 목록만 보고 끝난다. 이중화에서 두 서버에 다 걸려도 DB 의 자문 잠금이 한 대만
통과시킨다.

```bash
sudo systemctl list-timers '<slug>-sync.timer' '<slug>-metrics.timer'
journalctl -u <slug>-sync -u <slug>-metrics --since today
sudo systemctl start <slug>-sync          # 지금 한 번 — 차례가 된 것만
# 타이머 없이 깔려면(이미 걸린 것은 아래 disable 로 끈다)
sudo SYNC_ENABLED=0 METRICS_ENABLED=0 ./deploy.sh update
sudo systemctl disable --now <slug>-sync.timer <slug>-metrics.timer
```

**SP 기준정보를 처음 받은 뒤 한 번** — 관리 › 온톨로지 › 관계의 「CompCore 기본 관계」 에서
「만들기」 를 누른다. 부품 · 지그에 기준정보를 잇는 관계 종류(「적용 모델」 `uses_part` · 「서비스
부품」 `design_part` · 「대상 모델」 `verify_jig`)가 생겨야 부품 · 지그 화면의 「기준정보」 칸 ·
목록의 기준정보 거르개 · DOE 폴더의 적용 모델이 선다. 출발 타입(기본 모델 · 서비스 부품)을 아직 안
받았으면 그 줄은 「출발 타입 없음」 으로 남는다(받은 뒤 다시 누른다). 이미 있는 것은 건드리지 않는다.

## 6. 한 서버에 여러 플랫폼

같은 번들의 인스턴스든 다른 제품군이든 **slug 하나로 전부 갈린다**:

| | 값 |
| --- | --- |
| 설치 경로 | `~/apps/<slug>` |
| 데이터베이스 · 역할 | `<slug>` |
| systemd 유닛 | `<slug>.service` · `<slug>-worker.service` · `<slug>-mcp.service` |
| 포트 | 설치 때 준 `APP_PORT` (없으면 `BUILD_INFO` 의 `port`) · MCP 는 +2 (플랫폼마다 10씩 벌린다) |

**slug 가 겹치면 서로를 덮어쓴다.** 유닛 이름이 같으면 나중 배포가 앞의 것을
그대로 지우고, 그 사실은 아무 데도 안 적힌다. 설치된 인스턴스는 `/etc/platform-instances/` 에
한 파일씩 있다 — 어느 것이 있는지는 `ls` 로 본다.

---

## 7. 겪게 될 것들

전부 **증상이 원인을 안 가리키는** 부류다.

| 증상 | 원인과 해결 |
| --- | --- |
| `apptainer: command not found` | `sudo ./deploy.sh prepare` — 공식 PPA 를 더해 깐다. 폐쇄망이면 `.deb` 로 먼저(1. 서버 준비) |
| `prepare` 가 `Unable to locate package apptainer` 로 멈춘다 | **v0.1.0 번들이다** — PPA 없이 apt 에서 찾았다. 새 번들로 다시 돌리거나 `sudo add-apt-repository -y ppa:apptainer/ppa && sudo apt-get update` 후 `prepare` 를 다시 |
| 서비스가 `failed` | `journalctl -u <slug> -n 50` |
| **파일 업로드에서 `Read-only file system`** | `.env` 의 `FILESTORE_DIR` 가 bind-mount 밖을 가리킨다. `/data/filestore` 여야 한다 |
| 모든 페이지가 JSON 404 | SIF 에 `frontend/dist` 가 없다. 라우팅 버그처럼 보이지만 아니다 |
| 운영이 development 로 뜬다 | `.env` 에 BOM 이 붙어 **첫 줄 키만 조용히 무시**됐다 |
| 기동 거부: `JWT_SECRET` | 기본값 그대로다. 그것이 의도다 — `.env` 에 난수를 넣는다 |
| `connection refused` (DB) | `systemctl status postgresql`, `.env` 의 포트 확인 |
| 화면이 500, 로그에 "없는 컬럼" | 마이그레이션이 안 돌았다. `sudo ./deploy.sh update` |
| 포트가 이미 쓰인다 | 같은 서버의 다른 플랫폼과 겹쳤다. `ss -ltnp 'sport = :<포트>'` |
| 업로드 파일에 `Permission denied` | `sudo chown -R <계정>:<계정> ~/apps/<slug>/filestore` |
| **`bad interpreter: /usr/bin/env bash^M`** | 스크립트가 Windows 를 거치며 CRLF 가 됐다. 번들에서 푼 것을 그대로 쓴다(리눅스에서 만들어진다). 이미 섞였으면 `sed -i 's/\r$//' *.sh` |
| `운영 계정을 알 수 없습니다` | `root` 로 바로 ssh 했다. `OPERATOR=<계정> ./deploy.sh install` |
| `reset` 이 입력을 못 받고 끝난다 | TTY 가 없다. `ssh -t <계정>@<서버>` 로 붙는다 |
| MCP 가 `python3 -m venv 실패` | `sudo apt install python3-venv` 후 `sudo ./deploy.sh update` |
| Claude 에서 MCP 가 421 `Invalid Host header` | 비-localhost 로 열었는데 `MCP_ALLOWED_HOSTS` 가 안 맞는다. 5b 참고 |
| 이중화: postgres 가 안 뜨고 로그에 `pg-ha:` | 옛 주가 주로 뜨려 했다(guard). `sudo ./deploy.sh db-standby --from <지금 주>` |
| 이중화: 화면이 `/<slug>/` 밑에서 API 404 | `.env` 에 `PUBLIC_PATH=/<slug>` 가 없거나 nginx 가 접두어를 안 뗐다. `sudo ./deploy.sh render` 로 설정을 본다 |
| 이중화: 로그인이 유지되지 않는다(새로고침마다 로그인) | `.env` 에 `REFRESH_COOKIE_SECURE=true` 가 있는데 http 로 들어왔다 — 지우거나 false 로(앱이 https 일 때 스스로 붙인다). 또는 `TRUST_PROXY` 가 꺼져 앱이 https 인 줄 모른다 |
| 이중화: B 의 `install` 이 「DB 는 대기입니다」 로 멈춘다 | `/data/…/.env` 가 없다 — A 에서 `install` 을 먼저 |
| 설치 · 갱신 끝에 `127.0.0.1:<포트> 이 응답하지 않습니다` | **v0.3.0 번들은 10초만 기다렸다** — 첫 기동은 워커마다 CAD 엔진을 불러와 그보다 길 수 있다. 1분 뒤 `curl http://127.0.0.1:<포트>/api/health` 가 `ok` 면 정상. 새 번들은 60초 기다린다. 계속 없으면 `journalctl -u <slug> -n 80` |
| 해석 조건 저장이 「대상 솔버 ‘…’의 … 해석에서 받지 않습니다」 로 막힌다 | 그 케이스의 대상 솔버가 그 해석 · 항목을 받지 않는다(받아 둔 능력표 기준). 대상 솔버를 비우거나 바꾸게 한다. SimEngBay 를 올린 뒤라면 「서버 → 해석 쪽 능력표 → 갱신」 을 먼저 |
| 물성 목록이 비어 있다 | `.env` 의 `MATNEXUS_BASE_URL` · `MATNEXUS_TOKEN` 이 비었거나 망이 막혔다. `sudo ./deploy.sh status` 의 「물성(MatNexus)」 이 누구로 붙었는지 · 보이는 재료 수를 말한다(새 번들부터) |
| 이중화: B 의 `setup` 이 `invalid group 'postgres'` 로 멈춘다 | **v0.3.0 번들이다** — A 에서 받은 복제 비밀번호를 PostgreSQL 을 깔기 전에 제자리에 두려 했다. B 에서 `sudo apt-get install -y --no-install-recommends postgresql-16 postgresql-client-16 postgresql-contrib` 후 `setup` 을 다시(물음도 같게). 새 번들은 고쳐져 있다 |
| 이중화: 대기의 복제가 `끊김` | 주의 pg_hba 에 대기 IP 가 없거나 `/etc/pg-ha.replpass` 가 다르다. 주에서 `db-primary` 다시 → 대기에서 `db-standby` |

### `.env` 를 고친 뒤에는

```bash
sudo systemctl restart <slug>
```

포트를 바꿨으면 그것으로 충분하다 — **Apptainer 는 호스트 네트워크를 그대로 쓴다**
(포트 매핑이 없다).

---

## 8. 이중화 — 서버 두 대 · 메인 서버 뒤 · 자동 전환

설계와 결정은 저장소의 `docs/이중화-배포-설계.md`. 여기는 **손으로 치는 순서**다.

```
사용자 · 외부 AI ──HTTPS──▶ 메인 서버 (포탈 + nginx — 메인 서버 쪽이 관리)
                              /<slug>/… → 접두어를 벗겨 A · B 로 분배
                         ┌──────────┴──────────┐
                    서버 A                  서버 B          둘 다 활성 (앱 :8060 · MCP :8062)
                    PostgreSQL 주 ── 복제 ──▶ 대기          DB VIP(있으면) 가 주를 따라간다
                         └──── /data/<slug>/ 공용 ────┘      작업물 · 백업 · .env
```

| 무엇이 어디에 | |
| --- | --- |
| 코드(SIF) · 로그 · MCP venv | 각 서버 `~/apps/<slug>` (`INSTALL_DIR`) |
| 작업물 · 백업 · `.env` · 복제 비밀번호 | `/data/<slug>/{filestore,backup,.env,db/}` (`DATA_DIR` — 경로는 env) |
| 실험계획 공유 폴더 | `DOE_HOST_DIR` (해석과 함께 쓰는 자리 — 「5c」). `DATA_DIR` 를 주면 그 아래 `doe-export` 가 기본 |
| DB 원본 | 각 서버 로컬(`/var/lib/postgresql/16/main`) — `/data` 는 느려서 두지 않는다 |
| TLS · 로드밸런싱 · 접두어 벗기기 | **메인 서버의 nginx.** 우리는 넣어 달라고 할 조각(`~/apps/<slug>/main-server-nginx.conf`)을 만든다 |
| 호스트 수준 설정 | `/etc/platform-ha.conf` (역할 · 상대 IP · DB VIP · 호스트명) — 그 서버의 모든 플랫폼이 공유 |
| DB 주/대기 도구 | `/usr/local/sbin/pg-ha` (deploy.sh 가 깐다) · `/etc/pg-ha.conf` · `/etc/pg-ha.replpass` |

**운영 계정은 두 서버에서 같은 이름 · 같은 uid** 여야 한다 — `/data` 의 파일을 둘 다 읽고 써야 한다.

메인 서버가 없이 A · B 가 직접 받아야 하면 `LB_MODE=local WEB_VIP=<VIP>` — A · B 에 nginx + keepalived 웹 VIP + 자체 서명 인증서를 세운다(8.9).

### 8.1 최초 설치 — A(주) 먼저, 그다음 B

**가장 쉬운 길은 `setup` 이다.** 물음에 답하면 아래 단계를 순서대로 알아서 하고, 답한 값은
`/etc/platform-instances/<slug>.conf` · `/etc/platform-ha.conf` 에 남아 **다음부터는
`sudo ./deploy.sh update` 만** 치면 된다. 처음 하는 사람은 [번들의 「쉬운 설치」](쉬운-설치.md)를 본다.

```bash
# ── 서버 A ──   물음: 주(A) · 플랫폼 이름 · 화면 이름 · 포트 · 확장 · B 의 IP · 호스트명 · 공용 폴더
sudo ./deploy.sh setup
# ── 서버 B ──   물음: 대기(B) · 플랫폼 이름 · A 의 IP · 호스트명 · 공용 폴더 · A 의 계정
sudo ./deploy.sh setup           # A 에서 .env · 복제 비밀번호를 scp 로 받아 온다(A 계정 비밀번호를 한 번 묻는다)
```

`setup` 이 하는 것을 손으로 하면 이렇다(환경 변수 이름은 §0):

```bash
# ── 서버 A (주) ──
sudo APP_SLUG=<slug> APP_NAME=<이름> APP_PORT=<포트> EXTENSIONS=<확장> \
  HA_ROLE=master PEER_IP=<B의 IP> PUBLIC_HOST=<호스트명> DATA_DIR=/data/<slug> \
  ./deploy.sh prepare              # 패키지(postgresql-16 · keepalived) · DB 역할
sudo ./deploy.sh db-primary        # 복제 계정 · pg_hba · 감시 훅 · 원복 잠금. 비밀번호를 /data/…/db/ 에 둔다
sudo ./deploy.sh install           # .env(/data 에) · SIF · 마이그레이션 · 시드 · 유닛 · 메인 서버용 nginx 조각

# ── 서버 B (대기) ──  (같은 APP_* 값으로)
sudo APP_SLUG=<slug> APP_NAME=<이름> APP_PORT=<포트> EXTENSIONS=<확장> \
  HA_ROLE=backup PEER_IP=<A의 IP> PUBLIC_HOST=<호스트명> DATA_DIR=/data/<slug> \
  ./deploy.sh prepare
sudo ./deploy.sh db-standby        # A 에서 pg_basebackup — 기존 로컬 DB 는 옆으로 치운다
sudo ./deploy.sh install           # .env 는 /data 의 것을 그대로(만들지 않는다) · 마이그레이션은 이미 돼 있어 통과

# ── 메인 서버 쪽에 ──
cat ~/apps/<slug>/main-server-nginx.conf   # 이것을 그대로 넣어 달라고 한다

# 확인 (양쪽)
sudo ./deploy.sh status            # 앱 · 상대 앱 · 메인 서버 경유 health · pg-ha 역할 · 복제 지연 · VIP
```

**메인 서버 쪽에 부탁할 것** — 조각에 그대로 있다: `X-Forwarded-Proto $scheme` (앱이 https 인 줄 알아야 쿠키가 산다). 접두어 `/<slug>/` 는 벗겨 넘기든 그대로 넘기든 앱이 둘 다 받는다. MCP 경로는 `proxy_buffering off` · 긴 타임아웃.

**메인 서버가 아직 없어도** A · B 설치와 8.3 · 8.4 의 리허설은 전부 된다 — 화면은 `http://<A의 IP>:8060/<slug>/` 로 직접 본다(접두어를 붙여서). http 로 직접 보는 동안은 쿠키에 Secure 가 안 붙을 뿐 로그인 유지는 된다.

DB VIP 가 있으면 A 의 첫 명령부터 `DB_VIP=<주소>` 를 함께 준다. **없으면** 앱은 A 의 IP 로 DB 에 붙고 자동 승격은 꺼진다 — 받은 뒤 「8.5」.

### 8.1b DB VIP 도 `/data` 도 아직 없을 때 — 리허설은 된다

| 없는 것 | 대신 |
| --- | --- |
| **DB VIP** | `DB_VIP` 를 안 주면 keepalived 도 자동 승격도 없다. 앱은 A 의 IP 로 DB 에 붙는다. 승격은 손으로(8.3 「DB VIP 없이」). guard 는 VIP 없이도 상대에게 물어 동작한다. 받으면 8.5 |
| **`/data/<slug>`** | `DATA_DIR` 를 안 주면 각 서버 `~/apps/<slug>` 에 전부 둔다. **B 의 `.env` 와 복제 비밀번호는 A 의 것**이어야 한다 — `setup` 이 A 의 `~/apps/<slug>/handoff/` 에서 scp 로 받아 온다(손으로 하면 `scp <A>:~/apps/<slug>/handoff/.env ~/apps/<slug>/.env`, 복제 비밀번호는 `/etc/pg-ha.replpass` 에 root:postgres 640). 첨부는 서버마다 따로 쌓인다. **그래서 B 는 클론(대기)이다** — 메인 서버(포탈) 라우트는 A 하나, B 의 작업 워커 · 청소 타이머는 꺼 둔다(8.1c). 나중에 `/data` 가 오면 `~/apps/<slug>/{.env,filestore}` 를 옮기고 `sudo DATA_DIR=/data/<slug> ./deploy.sh update` — 양쪽, 그다음 B 에서 `sudo ./deploy.sh worker on` |

리허설에서 볼 수 있는 것: 복제(`db-status` 의 지연), 손 승격 · demote · `db-standby` 재구성, guard(옛 주 부팅), 두 앱 동시 운영(동시 편집 · 타이머 한 대만 · 웹훅 한 번만), B→A 업데이트, 재부팅. 못 보는 것: 자동 승격, 공용 첨부, 백업 폴더, 메인 서버 경유.

### 8.1c 공용 `/data` 가 없을 때 — B 는 클론, 작업 워커는 A 한 대만

**지금 운영이 이 모양이다**(ReportArchive 와 같다): 포탈 라우트는 A 하나, B 는 같은 버전 · A 의 DB 를
보며 대기한다. 이때 **B 의 작업 워커가 돌면 안 된다.** 워커는 DB 를 큐로 쓰므로 B 의 워커도 A 의 화면에서
건 작업을 집는다 — 그런데 올린 STEP 은 A 의 filestore 에 있고, B 가 만든 STEP · glTF · 실험계획 폴더는
B 의 filestore 에 남는다. 증상은 **「가끔」** 이다(2026-10-07 운영에서 실제로 났다):

- 버전 평가 · 지그 생성 · DOE 가 `import_step … FileNotFoundError` 로 실패한다(B 가 집었을 때만)
- 결과 3D 가 비고 STEP 다운로드가 「작업물 파일이 저장소에 존재하지 않습니다」(B 가 만든 것)
- 실험계획에 「보관 기한 경과로 정리되었습니다」 가 거짓으로 뜨고, **A 에 옛 사본이 있으면 「내보내기」 가
  옛 설계점을 해석으로 보낸다**

그래서 `deploy.sh` 는 **대기(`HA_ROLE=backup`)인데 작업물 폴더를 상대와 함께 보지 않으면**(DATA_DIR 가 없거나
네트워크 파일시스템이 아니면) 워커와 청소 타이머를 **끈 채로 깐다.** 한 번 정한 값은
`/etc/platform-instances/<slug>.conf` 의 `WORKER_ENABLED` 로 기억해, `update` · `restart` 가 다시 켜지 않는다.
유닛은 깔아 두므로 전환하는 날 한 줄로 켠다.

```bash
sudo ./deploy.sh worker          # 지금 값 (켬 / 끔)
sudo ./deploy.sh worker off      # 이 서버의 워커 · 청소 타이머를 끄고 기억
sudo ./deploy.sh worker on       # 켜고 기억 — 이 서버가 일을 받게 될 때
sudo ./deploy.sh status          # 「작업 워커」 칸이 끔인데 돌고 있으면 ⚠ 로 말한다
```

**이 기능 전의 번들이 깔린 B** 는 `update` 한 번이면 꺼진다. 그 전에 급하면 손으로:
`sudo systemctl disable --now <slug>-worker <slug>-cleanup.timer`.

**이미 B 의 워커가 일을 집었다면 — 한 번만 되살린다:**

```bash
# 1) B 에서 — 먼저 끈다
sudo ./deploy.sh worker off
# 2) A 에서 — B 가 집은 작업이 무엇인가 (B 의 호스트명은 B 에서 `hostname`)
sudo -u postgres psql <slug> -c "select kind, status, count(*) from jobs where worker_id like '<B 호스트명>:%' group by 1, 2"
# 3) A 에서 — B 가 만든 결과 파일을 A 로. 작업마다 폴더가 따로라 겹치지 않는다(있는 것은 건드리지 않음)
rsync -a --ignore-existing <계정>@<B>:<B 의 설치 폴더>/filestore/jobs/ <A 의 설치 폴더>/filestore/jobs/
```

- B 에서 **실패한** 작업(올린 STEP 을 못 찾음)은 A 에서 다시 건다 — 버전은 「이 버전으로 복원」, 지그는 다시
  생성, 실험계획은 「남은 설계점 이어서 생성」.
- **실험계획 폴더(`filestore/doe/`)는 옮기지 않는다.** A 와 B 에 서로 다른 때의 사본이 있을 수 있어 파일
  단위로 섞으면 표와 STEP 이 어긋난다. B 가 만든 스터디는 A 에서 **「재생성」** — 스냅샷(레시피 · 인자 ·
  시드 · 조건)으로 같은 설계점이 다시 선다. 해석으로 이미 보냈다면 재생성 뒤 다시 「내보내기」.

### 8.2 업데이트 — B 먼저, 그다음 A

```bash
# B 에서 (새 번들 안에서)
sudo ./deploy.sh update            # B 앱 중지 → SIF 교체 → 마이그레이션(주 DB 에 — 한 번만 돈다) → 기동
# A 에서
sudo ./deploy.sh update
```

B 의 작업 워커는 꺼 둔 채로 남는다(8.1c — `update` 가 기억한 값을 따른다). 한 대씩 하므로 **서비스는 끊기지 않는다** — 메인 서버의 nginx 가 멈춘 쪽을 빼고 보낸다(`max_fails=3`). 마이그레이션은 어느 서버에서 돌려도 주 DB 로 가고 두 번째는 할 일이 없다. 파괴적 마이그레이션(컬럼 삭제)은 옛 SIF 가 아직 도는 몇 분 동안 오류를 낼 수 있다 — 그런 릴리스는 두 대를 빠르게 잇달아 한다. 앱 포트 · MCP 포트 · slug 가 바뀌지 않는 한 메인 서버의 조각은 그대로다.

### 8.3 장애 — 무엇이 죽었나

| 죽은 것 | 저절로 | 사람이 |
| --- | --- | --- |
| **앱 한 대** | 메인 서버 nginx 가 3번 실패 뒤 뺀다. 살아나면 다시 넣는다 | `journalctl -u <slug>` |
| **서버 B(대기) 통째** | 아무 일도 없다. 복제만 멈춘다 | 살아나면 복제가 이어진다. `sudo ./deploy.sh db-status` 로 지연 확인. 오래 죽어 슬롯이 버려졌으면(`max_slot_wal_keep_size`) `db-standby` 로 다시 |
| **서버 A(주) 통째** | **DB VIP 가 있으면** 약 15초 뒤 B 가 승격되고 DB VIP → B. 마지막 몇 초의 쓰기는 유실될 수 있다. 앱은 B 만 남는다 | A 가 살아나도 **주로 못 뜬다**(guard). 「8.4」 대로 A 를 대기로. **B 의 워커가 꺼져 있으면(8.1c) 작업이 「대기」 에 머문다** — B 에서 `sudo ./deploy.sh worker on` |
| **주 DB 만**(A 의 postgres) | 위와 같다(`pg-ha check` 가 3번 실패 → VIP 이동 → 승격) | 같다 |
| **DB VIP 없이 A 통째** | 앱은 B 만 남지만 **DB 를 잃는다** | B 에서 `sudo ./deploy.sh db-promote` → `.env` 의 `DATABASE_URL` 호스트를 B 로 → `sudo ./deploy.sh restart` → `sudo ./deploy.sh worker on` → 포탈 라우트를 B 로. 공용 `/data` 가 없으면 **A 에 올린 파일 · 만든 결과는 B 에 없다** — A 가 살아나면 A 의 `filestore/imports` · `filestore/jobs` 를 B 로 `rsync -a --ignore-existing`(8.1c 와 방향만 반대), 실험계획은 B 에서 「재생성」 |
| **메인 서버** | 아무도 못 들어온다 — 메인 서버 쪽 일 | A · B 는 그대로 돈다. 급하면 `http://<A>:8060/<slug>/` 로 직접(접두어를 붙여서. http 라 리프레시 쿠키는 안 산다 — 확인용으로만) |
| **/data 가 안 보인다** | 작업물 · 백업이 멈춘다. 앱 재시작은 `.env` 를 못 읽어 실패한다(떠 있는 앱은 계속 돈다) | 마운트를 살린다. 그동안은 앱을 재시작하지 않는다 |

### 8.4 승격 뒤 원복 — 옛 주를 대기로, 그리고 (원하면) 다시 주로

승격된 채로 운영해도 된다 — **B 가 주인 것은 정상 상태다.** 필요한 것은 옛 주 A 를 대기로 돌려 다시 두 대가 되게 하는 것뿐이다.

```bash
# A 에서 — A 의 옛 데이터는 /var/lib/postgresql/16/main.old-<시각> 으로 옆에 남는다(한 벌만)
sudo ./deploy.sh db-standby --from <B의 IP>
sudo ./deploy.sh db-status        # 「대기 · streaming ← B」
```

굳이 A 를 다시 주로 하려면 **계획 전환** — 수십 초 중단, 유실 0:

```bash
# B(지금 주) 에서: 곱게 멈추고 「주 아님」 표시. 대기 A 가 남은 WAL 을 다 받는다
sudo ./deploy.sh db-demote
# A 에서: 승격. DB VIP 가 있으면 저절로 따라온다(check-primary)
sudo ./deploy.sh db-promote
# B 에서: A 의 대기로 재구성
sudo ./deploy.sh db-standby --from <A의 IP>
```

DB VIP 가 없을 때는 각 단계 사이에 `/data/…/.env` 의 `DATABASE_URL` 을 바꾸고 양쪽 앱을 재시작한다.

**작업 워커는 주를 따라간다**(공용 `/data` 가 없을 때 — 8.1c). 대기가 된 쪽에서 `sudo ./deploy.sh worker off`,
주가 된 쪽에서 `sudo ./deploy.sh worker on` — **끄는 쪽을 먼저.** 두 워커가 잠깐이라도 함께 돌면 그 사이에
집힌 작업의 파일이 갈라진다.

### 8.5 DB VIP 를 나중에 받았을 때

```bash
# 양쪽 모두
sudo DB_VIP=<주소> ./deploy.sh lb           # keepalived 에 DB VIP 인스턴스 · 감시 · 자동 승격
# 주 서버에서
sudo ./deploy.sh db-primary                  # /etc/pg-ha.conf 에 VIP 를 적는다(감시가 그것을 본다)
# /data/…/.env 의 DATABASE_URL 호스트를 VIP 로 → 양쪽 sudo systemctl restart <slug>
```

### 8.6 재부팅 점검

부팅 순서는 유닛이 정한다 — PostgreSQL → keepalived(그 뒤에 떠야 「아직 안 뜬 주」 를 죽었다고 보지 않는다) → 앱. 켠 뒤:

```bash
sudo ./deploy.sh status
```

- 「역할」 이 기대와 같은가(A 주 · B 대기). 옛 주가 guard 에 막혀 postgres 가 안 떴으면 `journalctl -u postgresql@16-main` 에 「pg-ha: …standby --from…」 이 있다 — 그대로 한다.
- DB VIP 가 주 DB 서버에 있나.
- 메인 서버 경유 health 가 200 인가.

### 8.7 스플릿 브레인 — 두 주가 되는 것을 막는 세 겹

1. **guard**(systemd `ExecStartPre`): 데이터 폴더가 「주」 모양인데 DB VIP 에서 다른 DB 가 응답하거나 상대가 주라고 답하면 postgres 를 **띄우지 않는다**.
2. **check-primary**: 내가 주라도 DB VIP 를 남이 쥐고 거기서 DB 가 응답하면 우선순위 +50 을 잃는다 — VIP 를 되찾지 못한다.
3. **demote 표시**(`/var/lib/pg-ha/demoted`): 계획 전환으로 내려온 주는 `db-standby` 전까지 안 뜬다.

셋 다 **주로 뜨는 것**만 막고 대기로 뜨는 것은 막지 않는다. 막혔을 때 할 일은 언제나 같다 — `db-standby --from <지금 주>`.

### 8.8 한 서버 두 대에 여러 플랫폼

`/etc/platform-ha.conf` · keepalived · PostgreSQL 주/대기는 **호스트에 하나**다. 두 번째 플랫폼(같은 번들의 다른 인스턴스든 다른 제품군이든)은 다른 `APP_SLUG` · `APP_PORT` 로 `prepare` → `install` 만 하면 메인 서버용 조각이 하나 더 생기고 같은 PostgreSQL 클러스터에 DB 하나가 더 생긴다(복제도 저절로 함께). `db-primary` · `db-standby` 는 **클러스터에 한 번**이면 된다 — 두 번째 플랫폼에서 다시 돌리면 pg_hba 만 갱신되고 같다.

### 8.9 메인 서버 없이 — A · B 가 직접 받을 때 (`LB_MODE=local`)

`LB_MODE=local WEB_VIP=<VIP>` 를 더해 8.1 을 그대로 하면 A · B 에 nginx(TLS 종단 · 접두어 벗기기 · 두 앱 분배)와 keepalived 웹 VIP(vrid 51, master 역할 서버가 쥔다)가 선다. 인증서는 A 가 자체 서명으로 만들어 `/data/…/tls/` 에 두고 B 가 가져간다. 정식 인증서를 받으면 두 서버의 `/etc/nginx/tls/server.{crt,key}` 를 바꾸고 `sudo systemctl reload nginx`.
