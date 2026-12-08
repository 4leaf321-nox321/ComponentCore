#!/usr/bin/env bash
# 배포 — 준비 · 설치 · 갱신 · 초기화 · 상태.
#
#   sudo ./deploy.sh prepare   최초 1회: apt 패키지, apptainer(공식 PPA), postgres, DB 역할·DB 생성
#   sudo ./deploy.sh install   SIF 배치 + .env 생성 + systemd + 마이그레이션 + 시드 + 기동
#   sudo ./deploy.sh update    SIF 교체 + 마이그레이션 + 재시작 (자료 그대로)
#   sudo ./deploy.sh reset     DB 통째로 초기화 (파괴적)
#   sudo ./deploy.sh status    서비스 상태 + /api/health
#   sudo ./deploy.sh           자동: 설치된 흔적이 없으면 install, 있으면 update
#   sudo ./deploy.sh remove    이 인스턴스를 서버에서 지운다 — 유닛 · DB · 설치 폴더 (공용 폴더는 남긴다)
#   sudo ./deploy.sh setup     **물어보고 알아서** — 이름 · 역할 · 상대 서버를 답하면 prepare → (DB 주/대기)
#                              → install 을 순서대로. 서버 두 대 첫 설치는 이것 하나면 된다.
#
# 서버 두 대 이중화(ha.sh · pg-ha.sh — 자세한 것은 README 「이중화」):
#   sudo ./deploy.sh db-primary | db-standby --from <IP> | db-promote | db-demote | db-status
#   sudo ./deploy.sh lb        메인 서버용 nginx 조각 · keepalived(DB VIP)를 env 에서 다시 만들고 반영
#
# **번들 하나로 여러 플랫폼(인스턴스)을 설치한다.** 어느 플랫폼인지는 `APP_SLUG` 가 정한다 —
# 처음 한 번 env 로 주면(`APP_SLUG=compcore APP_NAME="CompCore" APP_PORT=8060`)
# /etc/platform-instances/<slug>.conf 에 남아 다음부터는 `sudo APP_SLUG=compcore ./deploy.sh update` 로
# 충분하고, 이 서버에 인스턴스가 하나뿐이면 그것마저 생략된다. 안 주면 번들의 기본값
# (BUILD_INFO — 틀의 이름)으로 뜬다. slug 하나에서 DB · 유닛 · 경로 · 주소가 전부 나온다.
#
# 어디서 실행해도 된다. 짝이 되는 파일(app.sif · .env.example · 유닛 템플릿)을
# 자기 디렉터리에서 찾는다.

set -euo pipefail

err()  { echo "오류: $*" >&2; exit 1; }
info() { echo "==> $*"; }
warn() { echo "경고: $*" >&2; }

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# ───────────────────────── 번들이 알려 주는 것 ─────────────────────────
[[ -f "$HERE/BUILD_INFO" ]] || err "BUILD_INFO 가 없습니다 ($HERE). 릴리스 번들 안에서 실행하세요."
bundle() { sed -n "s|^$1=||p" "$HERE/BUILD_INFO" | tail -n1; }

APP_NAME_DEFAULT="$(bundle app_name)"
APP_SLUG_DEFAULT="$(bundle app_slug)"
APP_PORT_DEFAULT="$(bundle port)"
VERSION="$(bundle version)"
[[ -n "$APP_SLUG_DEFAULT" && -n "$APP_NAME_DEFAULT" ]] || err "BUILD_INFO 에 app_name/app_slug 가 없습니다."

# ───────────────────────── 사전 확인 ─────────────────────────
# 'render' 는 아무것도 바꾸지 않는다 — root 없이 유닛 · nginx · keepalived 설정을 보여 준다.
RENDER_ONLY=0; [[ "${1:-}" =~ ^(render|units|-h|--help|help)$ ]] && RENDER_ONLY=1
[[ "${1:-}" == "setup" && "${2:-}" == "--plan" ]] && RENDER_ONLY=1
[[ $EUID -eq 0 || $RENDER_ONLY -eq 1 ]] || err "root 로 실행하세요 (sudo)"

OPERATOR="${OPERATOR:-${SUDO_USER:-}}"
[[ -n "$OPERATOR" && "$OPERATOR" != "root" ]] \
    || err "운영 계정을 알 수 없습니다. 일반 사용자로 sudo 하거나 OPERATOR=<이름> 을 주세요."
[[ $RENDER_ONLY -eq 1 ]] || id "$OPERATOR" >/dev/null 2>&1 || err "그런 계정이 없습니다: $OPERATOR"

# ───────────────────────── 이 설치는 무슨 플랫폼인가 ─────────────────────────
# 우선순위: env > /etc/platform-instances/<slug>.conf(지난 설치가 남긴 것) > 번들 기본값.
ETC="${ETC:-}"
INSTANCES_DIR="$ETC/etc/platform-instances"
instance_conf_get() { [[ -f "$INSTANCES_DIR/$1.conf" ]] && sed -n "s|^$2=||p" "$INSTANCES_DIR/$1.conf" | tail -n1 || true; }

if [[ -z "${APP_SLUG:-}" ]]; then
    # slug 를 안 줬다 — 이 서버에 설치된 인스턴스가 하나면 그것, 여럿이면 물어본다.
    mapfile -t _known < <(ls "$INSTANCES_DIR"/*.conf 2>/dev/null | xargs -rn1 basename | sed 's/\.conf$//')
    if [[ ${#_known[@]} -eq 1 ]]; then
        APP_SLUG="${_known[0]}"
    elif [[ ${#_known[@]} -gt 1 ]]; then
        err "이 서버에 인스턴스가 여럿입니다: ${_known[*]} — APP_SLUG=<slug> 로 어느 것인지 주세요."
    else
        APP_SLUG="$APP_SLUG_DEFAULT"
    fi
fi
[[ "$APP_SLUG" =~ ^[a-z][a-z0-9]{0,31}$ ]] || err "APP_SLUG 는 소문자·숫자 한 덩어리 32자 이내여야 합니다: $APP_SLUG"
APP_NAME="${APP_NAME:-$(instance_conf_get "$APP_SLUG" APP_NAME)}"; APP_NAME="${APP_NAME:-$APP_NAME_DEFAULT}"
APP_TAGLINE="${APP_TAGLINE:-$(instance_conf_get "$APP_SLUG" APP_TAGLINE)}"
EXTENSIONS="${EXTENSIONS-$(instance_conf_get "$APP_SLUG" EXTENSIONS)}"
APP_PORT="${APP_PORT:-$(instance_conf_get "$APP_SLUG" APP_PORT)}"; APP_PORT="${APP_PORT:-$APP_PORT_DEFAULT}"

# **설치 경로·DB·유닛 이름이 전부 slug 에서 나온다.** 한 서버에 여러 플랫폼을
# 얹을 때 이것이 겹치면 서로를 덮어쓴다.
INSTALL_DIR="${INSTALL_DIR:-$(instance_conf_get "$APP_SLUG" INSTALL_DIR)}"
INSTALL_DIR="${INSTALL_DIR:-/home/$OPERATOR/apps/$APP_SLUG}"
PG_VERSION="${PG_VERSION:-16}"                          # 두 서버가 같아야 복제가 된다
DB_NAME="${DB_NAME:-$APP_SLUG}"
DB_USER="${DB_USER:-$APP_SLUG}"
SERVICE_NAME="$APP_SLUG"
SERVICE_UNIT="/etc/systemd/system/${SERVICE_NAME}.service"

# sed 치환값에 들어가면 뜻을 갖는 글자(& | \)를 막는다 — 이름에 '&' 가 있으면 매치 전체가 들어간다.
sed_escape() { printf '%s' "$1" | sed -e 's/[&|\\]/\\&/g'; }

# 이 인스턴스의 설정을 남긴다 — 다음 배포가 기억한다.
instance_save() {
    mkdir -p "$INSTANCES_DIR"
    cat > "$INSTANCES_DIR/$APP_SLUG.conf" <<EOF
# $APP_NAME ($APP_SLUG) — deploy.sh 가 기억한다(env 로 덮으면 갱신). 설치 뒤 slug 는 바꾸지 않는다.
APP_NAME=$APP_NAME
APP_TAGLINE=$APP_TAGLINE
APP_PORT=$APP_PORT
EXTENSIONS=$EXTENSIONS
INSTALL_DIR=$INSTALL_DIR
DATA_DIR=${DATA_DIR:-}
BACKUP_HOST_DIR=${BACKUP_HOST_DIR:-}
DOE_HOST_DIR=${DOE_HOST_DIR:-}
WORKER_ENABLED=${WORKER_ENABLED:-}
EOF
    chmod 644 "$INSTANCES_DIR/$APP_SLUG.conf"
}

as_op() { sudo -u "$OPERATOR" "$@"; }

# ───────────────────────── 이중화 · 공용 스토리지 ─────────────────────────
# ha.sh 가 /etc/platform-ha.conf(호스트) 와 $INSTALL_DIR/deploy.conf(플랫폼) 를 읽어
# HA_ROLE · LB_MODE · PEER_IP · DB_VIP · PUBLIC_HOST · DATA_DIR (local 이면 WEB_VIP) 를 채운다(env 가 우선).
[[ -f "$HERE/ha.sh" ]] || err "ha.sh 가 $HERE 에 없습니다 (릴리스 번들에서 실행하세요)"
# shellcheck disable=SC1091
source "$HERE/ha.sh"
SELF_IP_GIVEN="${SELF_IP:-}"   # env 로 직접 준 것만 — setup 이 다시 잴 때 이것은 지킨다
ha_load

# **무엇이 공용이고 무엇이 로컬인가.** DATA_DIR(/data/<공통폴더>/<slug>)를 주면 첨부 · 백업 ·
# 인증서 · .env 는 거기(두 서버가 같이 본다), 코드(SIF) · 로그는 이 서버($INSTALL_DIR)다.
# 안 주면 지금까지처럼 전부 $INSTALL_DIR — 단독 서버.
if [[ -n "$DATA_DIR" ]]; then
    ENV_FILE="$DATA_DIR/.env"
    FILESTORE_HOST_DIR="$DATA_DIR/filestore"
    BACKUP_HOST_DIR="$DATA_DIR/backup"
else
    ENV_FILE="$INSTALL_DIR/.env"
    FILESTORE_HOST_DIR="$INSTALL_DIR/filestore"
    BACKUP_HOST_DIR="${BACKUP_HOST_DIR:-}"
fi
LOG_HOST_DIR="$INSTALL_DIR/logs"

# **실험계획(DOE)이 STEP 을 쏟는 공유 폴더.** 해석(ANSYS)을 도는 쪽이 같은 자리를 본다 —
# 대개 파일 서버의 마운트(예: /mnt/share/CompCore)다.
#
# **안 정해도 DOE 는 만들어진다** — 설계점 STEP 은 서버 보관 폴더(filestore/doe/…)에 쌓인다.
# 막히는 것은 **「보내기」** 하나다: 유닛에 bind 가 없으면 `POST /doe/{id}/export` 가
# 「공유 폴더에 쓸 수 없습니다」 로 거절한다(조용히 컨테이너 안에 쓰지 않는다 — 그러면 이미지를
# 바꾸는 날 결과가 통째로 사라진다). 보관 폴더의 원본은 남으므로 폴더를 정한 뒤 다시 보내면 된다.
# 공용 스토리지(DATA_DIR)를 쓰면 그 아래를 기본값으로 삼는다.
DOE_HOST_DIR="${DOE_HOST_DIR:-$(instance_conf_get "$APP_SLUG" DOE_HOST_DIR)}"
if [[ -z "$DOE_HOST_DIR" && -n "$DATA_DIR" ]]; then DOE_HOST_DIR="$DATA_DIR/doe-export"; fi

# **작업 워커는 어느 서버에서 도나.** 워커는 DB 를 큐로 쓴다 — 어느 서버의 워커든 주 DB 의 작업을
# 집는다. 그런데 작업의 파일(올린 STEP · 만든 STEP/glTF · 실험계획 서버 보관 폴더)은 그 서버의
# filestore 에 있다. **두 서버가 filestore 를 함께 보지 않으면**(공용 DATA_DIR 가 없거나 로컬
# 디스크면) 대기(클론) 서버의 워커가 주 서버 화면에서 건 작업을 집어, 올린 STEP 을 못 찾아 실패하고
# 만든 결과는 주 서버 화면에서 안 보인다(2026-10-07 운영에서 실제로 났다 — 증상이 「가끔」 이다).
# 그래서 그때 대기 서버는 워커 · 청소 타이머를 **끈 채로 둔다**(ReportArchive 와 같은 클론 운영 —
# 포탈 라우트는 주 서버 하나). 전환하는 날 `sudo ./deploy.sh worker on`. 한 번 정하면 기억한다.
shared_store() {  # 작업물 폴더를 두 서버가 함께 보는가 — 네트워크 파일시스템이면 그렇다고 본다
    [[ -n "$DATA_DIR" ]] || return 1
    local probe="$DATA_DIR" fstype
    [[ -e "$probe" ]] || probe="$(dirname "$DATA_DIR")"
    fstype="$(findmnt -n -o FSTYPE -T "$probe" 2>/dev/null || true)"
    [[ "$fstype" =~ ^(nfs|nfs4|cifs|smb3|ceph|glusterfs|lustre|gpfs|fuse\.sshfs) ]]
}
WORKER_ENABLED="${WORKER_ENABLED:-$(instance_conf_get "$APP_SLUG" WORKER_ENABLED)}"
if [[ -z "$WORKER_ENABLED" ]]; then
    if [[ "$HA_ROLE" == "backup" ]] && ! shared_store; then WORKER_ENABLED=0; else WORKER_ENABLED=1; fi
fi
[[ "$WORKER_ENABLED" == "0" || "$WORKER_ENABLED" == "1" ]] || err "WORKER_ENABLED 는 0 또는 1 입니다: $WORKER_ENABLED"
# 앱이 DB 를 찾는 주소 — DB VIP 가 있으면 그것, 이중화인데 아직 없으면 주(master) 서버, 아니면 로컬.
if [[ -n "$DB_VIP" ]]; then DB_HOST="$DB_VIP"
elif [[ "$HA_ROLE" == "backup" ]]; then DB_HOST="$PEER_IP"
elif [[ "$HA_ROLE" == "master" ]]; then DB_HOST="$SELF_IP"
else DB_HOST="localhost"; fi
DB_HOST="${DB_HOST_OVERRIDE:-$DB_HOST}"

# 데이터 소스 동기화 · 지표 다시 계산 타이머 — StandardPlatform 에서 들인 온톨로지의 것(ADR 0008).
# 둘 다 「차례가 된 것」 을 데이터 작업(tasks)으로 넣기만 하고 돌리는 것은 워커다. 소스 · 지표가
# 없으면 목록만 보고 끝난다.
SYNC_SERVICE_NAME="${APP_SLUG}-sync"
SYNC_SERVICE_UNIT="/etc/systemd/system/${SYNC_SERVICE_NAME}.service"
SYNC_TIMER_UNIT="/etc/systemd/system/${SYNC_SERVICE_NAME}.timer"
SYNC_ENABLED="${SYNC_ENABLED:-1}"                      # 0 으로 두면 타이머 안 설치
METRICS_SERVICE_NAME="${APP_SLUG}-metrics"
METRICS_SERVICE_UNIT="/etc/systemd/system/${METRICS_SERVICE_NAME}.service"
METRICS_TIMER_UNIT="/etc/systemd/system/${METRICS_SERVICE_NAME}.timer"
METRICS_ENABLED="${METRICS_ENABLED:-1}"                # 0 으로 두면 타이머 안 설치

# 작업 워커 — 파일 가져오기처럼 오래 걸리는 일을 요청 밖에서 돌린다. 앱과 같은 SIF.
# **없으면 파일 가져오기가 영영 「대기」 다.** 두 서버에 하나씩 뜬다(docs/작업-워커-설계.md).
WORKER_SERVICE_NAME="${APP_SLUG}-worker"
WORKER_SERVICE_UNIT="/etc/systemd/system/${WORKER_SERVICE_NAME}.service"

# ───────────────────────── MCP 서버 (Claude 연동, 선택) ─────────────────────────
# 별도 venv + 별도 systemd 유닛. 백엔드 SIF 와 의존성이 충돌해 컨테이너에 못 넣는다.
MCP_SERVICE_NAME="${APP_SLUG}-mcp"
MCP_SERVICE_UNIT="/etc/systemd/system/${MCP_SERVICE_NAME}.service"
# 설치된 systemd 유닛에서 Environment=KEY=VALUE 값을 읽는다(없으면 빈 문자열).
# → 한 번 배포한 MCP 설정을 다음 배포가 자동으로 기억하게 하는 장치.
unit_env() {  # $1=key
    [[ -f "$MCP_SERVICE_UNIT" ]] || return 0
    sed -n "s|^Environment=$1=||p" "$MCP_SERVICE_UNIT" | tail -n1
}

MCP_ENABLED="${MCP_ENABLED:-1}"                        # 0 으로 두면 MCP 전체 건너뜀
# 우선순위: 명시한 env > 설치된 유닛에 저장된 값 > 기본값(번들의 BUILD_INFO).
# → 최초 한 번 'MCP_HOST=0.0.0.0 ./deploy.sh' 하면, 이후 './deploy.sh update' 가
#   매번 다시 지정하지 않아도 같은 값을 유지한다(되돌리려면 그때만 env 로 덮어쓰기).
# **앱 포트 +2** — 인스턴스마다 앱 포트가 다르므로 번들의 mcp_port 는 기본 포트일 때만 맞는다.
MCP_PORT_DEFAULT="$(bundle mcp_port)"
[[ "$APP_PORT" == "$APP_PORT_DEFAULT" && -n "$MCP_PORT_DEFAULT" ]] || MCP_PORT_DEFAULT=$((APP_PORT + 2))
MCP_HOST="${MCP_HOST:-$(unit_env MCP_HOST)}"
# 이중화면 상대 서버의 nginx 도 이 MCP 에 붙어야 한다 — 로컬에만 열면 절반의 요청이 502 다.
[[ -n "$HA_ROLE" ]] && MCP_HOST="${MCP_HOST:-0.0.0.0}"; MCP_HOST="${MCP_HOST:-127.0.0.1}"
MCP_PORT="${MCP_PORT:-$(unit_env MCP_PORT)}";  MCP_PORT="${MCP_PORT:-$MCP_PORT_DEFAULT}"
MCP_API_BASE="${MCP_API_BASE:-$(unit_env PLATFORM_API_BASE)}"
MCP_API_BASE="${MCP_API_BASE:-http://127.0.0.1:$APP_PORT}"
# DNS rebinding 보호 허용 Host(쉼표구분). 비우면 server.py 가 비-localhost 바인딩 시
# 보호를 끈다(사내망). 외부 노출 시 도메인/IP 지정 권장. 이 값도 위처럼 기억된다.
MCP_ALLOWED_HOSTS="${MCP_ALLOWED_HOSTS:-$(unit_env MCP_ALLOWED_HOSTS)}"
# 우리 nginx(LB_MODE=local)는 Host 를 그대로 넘기므로 공개 호스트명이 허용 목록에 있어야 한다.
# 메인 서버의 nginx 가 무엇을 넘기는지는 모르므로 그때는 비워 둔다(0.0.0.0 이면 보호를 끈다 — 사내망).
[[ "$HA_ROLE" != "" && "$LB_MODE" == "local" && -z "$MCP_ALLOWED_HOSTS" ]] && MCP_ALLOWED_HOSTS="$PUBLIC_HOST,$WEB_VIP,$SELF_IP,$PEER_IP"

# ───────────────────────── 조각들 ─────────────────────────
# apptainer 는 **우분투 기본 저장소에 없다** — 공식 PPA 에만 있다. `apt-get install apptainer`
# 를 바로 부르면 새 서버에서 「Unable to locate package」 로 멈추고, set -e 라 그 뒤의 준비가
# 통째로 안 된다. CI(`.github/actions/apptainer`)가 까는 길과 같은 길로 간다.
APPTAINER_PPA="ppa:apptainer/ppa"
APPTAINER_DOCS="https://apptainer.org/docs/admin/main/installation.html"
APPTAINER_DEBS="https://github.com/apptainer/apptainer/releases"
OS_RELEASE="${OS_RELEASE:-/etc/os-release}"

# **source 하지 않는다** — os-release 의 VERSION 이 번들 버전(VERSION)을 덮는다.
os_id() { sed -n 's/^ID=//p' "$OS_RELEASE" 2>/dev/null | tr -d '"'; }

ensure_apptainer() {
    if command -v apptainer >/dev/null 2>&1; then
        info "apptainer 가 이미 있습니다: $(apptainer --version 2>/dev/null || echo '?')"
        return 0
    fi
    # **번들에 동봉한 .deb 가 1순위.** 폐쇄망 서버는 PPA 에 못 닿아 사람이 .deb 를 구해 와야 했다
    # (첫 서버 설치 때 실제로 겪었다). build_bundle.sh 가 빌드 머신(PPA 있음 · 운영과 같은
    # 우분투 24.04/amd64)에서 apptainer 와 최소 서버에 없을 수 있는 의존성을 받아 둔다.
    local debs="${HERE:-.}/apptainer_debs"
    if compgen -G "$debs/*.deb" >/dev/null; then
        info "apptainer 설치 (번들 동봉 .deb)"
        # apt 가 닿으면 나머지 의존성까지 함께 풀고, 완전 차단이면 dpkg 로 바로.
        if apt-get install -y "$debs"/*.deb 2>/dev/null \
            || { dpkg -i "$debs"/*.deb 2>/dev/null && { apt-get install -y -f 2>/dev/null || true; }; }; then
            if command -v apptainer >/dev/null 2>&1; then
                info "apptainer 설치: $(apptainer --version 2>/dev/null || echo '?')"
                return 0
            fi
        fi
        warn "동봉 .deb 로는 설치되지 않았습니다 — 저장소 · PPA 를 차례로 시도합니다."
    fi
    # 이미 닿는 저장소(사내 미러 등)에 있으면 그것을 쓴다 — PPA 를 굳이 더하지 않는다.
    if apt-cache policy apptainer 2>/dev/null | grep -q 'Candidate: [0-9]'; then
        info "apptainer 설치 (이미 닿는 저장소에서)"
        apt-get install -y --no-install-recommends apptainer
        return 0
    fi
    if [[ "$(os_id)" != "ubuntu" ]]; then
        err "apt 에서 apptainer 를 찾을 수 없고 우분투가 아니라 PPA 를 쓸 수 없습니다. $APPTAINER_DOCS 대로 먼저 설치하고 'sudo ./deploy.sh prepare' 를 다시 돌리세요 — 이미 만든 DB·폴더는 그대로 둡니다."
    fi
    info "apptainer 공식 PPA 추가: $APPTAINER_PPA"
    if ! { apt-get install -y --no-install-recommends software-properties-common \
            && add-apt-repository -y "$APPTAINER_PPA" \
            && apt-get update; }; then
        err "PPA 를 추가하지 못했습니다 — 서버가 ppa.launchpadcontent.net 에 닿지 않는 것 같습니다(폐쇄망·프록시). 이 번들에는 apptainer_debs/ 가 없습니다 — 새 릴리스 번들(.deb 동봉)을 쓰거나, 닿는 PC 에서 apptainer .deb 를 받아($APPTAINER_DEBS) 옮기고 'sudo apt install ./apptainer_*.deb' 로 설치한 뒤 'sudo ./deploy.sh prepare' 를 다시 돌리세요 — 이미 만든 DB·폴더는 그대로 둡니다."
    fi
    apt-get install -y --no-install-recommends apptainer \
        || err "PPA 를 더했는데 apptainer 를 설치하지 못했습니다 — 위의 apt 출력을 확인하세요."
    info "apptainer 설치: $(apptainer --version 2>/dev/null || echo '?')"
}

ensure_dirs() {
    info "설치 폴더 준비: $INSTALL_DIR$( [[ -n "$DATA_DIR" ]] && echo " · 공용 $DATA_DIR" )"
    # **운영 데이터는 SIF 밖이다.** 이미지가 통째로 교체돼도 살아남아야 한다.
    as_op mkdir -p "$INSTALL_DIR" "$LOG_HOST_DIR"
    if [[ -n "$DATA_DIR" ]]; then
        [[ -d "$(dirname "$DATA_DIR")" ]] || err "공용 폴더가 없습니다: $(dirname "$DATA_DIR") — /data 가 마운트됐는지 확인하세요"
        mkdir -p "$DATA_DIR" "$FILESTORE_HOST_DIR" "$BACKUP_HOST_DIR" "$DATA_DIR/tls" "$DATA_DIR/db"
        chown "$OPERATOR:$OPERATOR" "$DATA_DIR" "$FILESTORE_HOST_DIR" "$BACKUP_HOST_DIR"
    else
        as_op mkdir -p "$FILESTORE_HOST_DIR"
    fi
    if [[ -n "$DOE_HOST_DIR" ]]; then
        # 마운트가 아직 안 올라온 자리에 폴더만 만들면, 해석 쪽은 빈 폴더를 보고 우리는 쓴 줄 안다.
        [[ -d "$(dirname "$DOE_HOST_DIR")" ]] \
            || err "실험계획 공유 폴더의 상위가 없습니다: $(dirname "$DOE_HOST_DIR") — 마운트를 먼저 올리세요"
        mkdir -p "$DOE_HOST_DIR"
        chown "$OPERATOR:$OPERATOR" "$DOE_HOST_DIR" 2>/dev/null \
            || warn "공유 폴더의 소유자를 못 바꿨습니다($DOE_HOST_DIR) — 네트워크 마운트면 정상입니다. 쓸 수 있는지는 install 끝에 확인하세요."
    fi
    instance_save
    ha_save
}

generate_env_if_missing() {
    # **있으면 손대지 않는다.** 여기에 JWT 비밀키가 있어서, 덮으면 전원이 다시
    # 로그인한다. 그리고 그것은 배포가 할 일이 아니다.
    [[ -f "$ENV_FILE" ]] && { info ".env 가 이미 있습니다($ENV_FILE) — 그대로 둡니다."; return 0; }
    [[ -f "$HERE/.env.example" ]] || err ".env.example 이 스크립트 옆에 없습니다 ($HERE)"
    # 비밀번호는 **주 DB** 에서 돌린다. 대기 서버(읽기 전용)에서는 할 수 없다 — 이중화의 두 번째
    # 서버는 공용 폴더의 .env 를 그대로 쓰므로 여기 올 일이 없다. 왔다면 순서가 틀린 것이다.
    if pg_in_recovery; then
        if [[ -n "$DATA_DIR" ]]; then
            err "이 서버의 DB 는 대기입니다. .env 는 주 서버에서 install 할 때 $ENV_FILE 에 만들어집니다 — 주 서버에서 먼저 install"
        else
            err "이 서버의 DB 는 대기입니다. 공용 폴더(DATA_DIR)가 없으니 주 서버의 .env 를 그대로 복사해 두세요:
  scp <주 서버>:$INSTALL_DIR/.env $ENV_FILE   (JWT 비밀 · DB 주소가 두 서버에서 같아야 합니다)"
        fi
    fi

    local pw secret
    pw="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
    secret="$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')"

    info ".env 생성 (난수 비밀키 + DB 비밀번호)"
    # **DB 비밀번호를 여기서 돌린다.** 그래야 .env 와 Postgres 역할이 반드시
    # 같은 값을 갖는다 — 따로 두면 언제 어긋났는지 알 방법이 없다.
    sudo -u postgres psql -v ON_ERROR_STOP=1 <<SQL
ALTER USER "$DB_USER" WITH PASSWORD '$pw';
SQL

    sed -e "s|REPLACE_WITH_RANDOM_48_CHAR_SECRET|$secret|" \
        -e "s|REPLACE_DB_USER|$DB_USER|" \
        -e "s|REPLACE_DB_PASSWORD|$pw|" \
        -e "s|REPLACE_DB_NAME|$DB_NAME|" \
        -e "s|@localhost:5432/|@$DB_HOST:5432/|" \
        -e "s|^PORT=.*|PORT=$APP_PORT|" \
        -e "s|^APP_SLUG=.*|APP_SLUG=$APP_SLUG|" \
        -e "s|^APP_NAME=.*|APP_NAME=$(sed_escape "$APP_NAME")|" \
        -e "s|^APP_TAGLINE=.*|APP_TAGLINE=$(sed_escape "$APP_TAGLINE")|" \
        -e "s|^EXTENSIONS=.*|EXTENSIONS=$EXTENSIONS|" \
        "$HERE/.env.example" > "$ENV_FILE"
    if [[ -n "$BACKUP_HOST_DIR" ]]; then
        # 컨테이너 안에서 보이는 경로다 — 유닛이 $BACKUP_HOST_DIR 를 /data/backup 에 건다.
        sed -i -e "s|^# BACKUP_DIR=.*|BACKUP_DIR=/data/backup|" "$ENV_FILE"
    fi
    if [[ -n "$DOE_HOST_DIR" ]]; then
        # 컨테이너 안 경로다 — 유닛이 $DOE_HOST_DIR 를 /data/doe-export 에 건다.
        sed -i -e "s|^# *DOE_EXPORT_ROOT=.*|DOE_EXPORT_ROOT=/data/doe-export|" "$ENV_FILE"
    fi
    if [[ -n "$HA_ROLE" ]]; then
        # 프록시 뒤 · 경로 접두어. nginx 가 /<slug>/ 를 떼고 넘기고, 앱은 화면 · 쿠키 · API 주소를
        # 이 접두어 아래로 맞춘다. 쿠키의 Secure 는 요청이 https 인지 보고 앱이 스스로 붙인다 —
        # 여기서 강제로 켜면 메인 서버 없이 IP 로 확인하는 동안 새로고침마다 로그인 화면이다.
        cat >> "$ENV_FILE" <<EOF

# --- 이중화 · 프록시 뒤 (deploy.sh 가 넣었다) ---
# https://$PUBLIC_HOST/$APP_SLUG/ — nginx 가 접두어를 떼고 넘긴다. 화면 · 쿠키 · API 가 이 아래로 맞춰진다.
PUBLIC_PATH=/$APP_SLUG
# X-Forwarded-* 를 믿는다 — 프록시(nginx) 뒤에서만 켠다.
TRUST_PROXY=true
EOF
    fi
    chown "$OPERATOR:$OPERATOR" "$ENV_FILE"
    # 비밀키가 들어 있다. 남이 읽을 이유가 없다.
    chmod 600 "$ENV_FILE"
    warn "$ENV_FILE 를 만들었습니다 — 공개 전에 CORS·백업 경로를 확인하세요."
}

# 이름 · 설명 · 확장은 배포로 바꿀 수 있다 — `sudo EXTENSIONS=hub,bom ./deploy.sh update`.
# **slug 만은 못 바꾼다** — DB · 쿠키 · 토큰 · 유닛 이름이 전부 거기서 나왔다.
sync_env_identity() {
    [[ -f "$ENV_FILE" ]] || return 0
    local current; current="$(sed -n 's|^APP_SLUG=||p' "$ENV_FILE" | tail -n1)"
    if [[ -n "$current" && "$current" != "$APP_SLUG" ]]; then
        err ".env 의 APP_SLUG 는 $current 인데 지금은 $APP_SLUG 입니다 — slug 는 설치 뒤 바꿀 수 없습니다 (다른 인스턴스면 APP_SLUG=$current 로)"
    fi
    local key value
    for key in APP_SLUG APP_NAME APP_TAGLINE EXTENSIONS; do
        value="${!key}"
        if grep -q "^$key=" "$ENV_FILE"; then
            sed -i "s|^$key=.*|$key=$(sed_escape "$value")|" "$ENV_FILE"
        else
            printf '%s=%s\n' "$key" "$value" >> "$ENV_FILE"
        fi
    done
}

# **`.env` 의 경로는 유닛이 거는 자리와 같아야 한다** — 공유 폴더 · 백업 폴더를 설치 뒤에 정해도
# 맞춘다. 이 값들은 `.env` 를 처음 만들 때만 채워졌다. 그래서 나중에 `DOE_HOST_DIR=… update` 를
# 하면 유닛은 폴더를 거는데 앱은 기본 경로를 봐서 「보내기」 가 실패했다(2026-10-04). 비밀키 ·
# DB 같은 다른 줄은 건드리지 않는다.
set_env_key() {  # $1=key $2=value — 있으면 바꾸고, 주석으로만 있으면 풀고, 없으면 덧붙인다
    local key="$1" value="$2" current
    current="$(sed -n "s|^$key=||p" "$ENV_FILE" | tail -n1)"
    [[ "$current" == "$value" ]] && return 0
    if grep -q "^$key=" "$ENV_FILE"; then
        warn ".env 의 $key 를 바꿉니다: ${current:-(빈 값)} → $value (유닛이 거는 자리와 같아야 합니다)"
        sed -i "s|^$key=.*|$key=$(sed_escape "$value")|" "$ENV_FILE"
    elif grep -q "^# *$key=" "$ENV_FILE"; then
        sed -i "0,/^# *$key=/{s|^# *$key=.*|$key=$(sed_escape "$value")|}" "$ENV_FILE"
    else
        printf '%s=%s\n' "$key" "$value" >> "$ENV_FILE"
    fi
    info ".env: $key=$value"
}

sync_env_paths() {
    [[ -f "$ENV_FILE" ]] || return 0
    if [[ -n "$DOE_HOST_DIR" ]]; then set_env_key DOE_EXPORT_ROOT /data/doe-export; fi
    if [[ -n "$BACKUP_HOST_DIR" ]]; then set_env_key BACKUP_DIR /data/backup; fi
    return 0
}

place_sif() {
    [[ -f "$HERE/app.sif" ]] || err "app.sif 가 $HERE 에 없습니다 (릴리스 번들에서 실행하세요)"
    info "app.sif 배치 → $INSTALL_DIR/app.sif"
    install -o "$OPERATOR" -g "$OPERATOR" -m 644 "$HERE/app.sif" "$INSTALL_DIR/app.sif"
}

# 컨테이너 안에서 한 번 실행. **웹 서비스와 같은 SIF·같은 .env 를 쓴다** —
# 다른 파이썬으로 마이그레이션을 돌리면 그 둘이 다른 스키마를 볼 수 있다.
in_container() {
    local backup_bind=()
    [[ -n "$BACKUP_HOST_DIR" ]] && backup_bind=(--bind "$BACKUP_HOST_DIR:/data/backup")
    as_op apptainer exec \
        --bind "$ENV_FILE:/opt/app/backend/.env:ro" \
        --bind "$FILESTORE_HOST_DIR:/data/filestore" \
        --bind "$LOG_HOST_DIR:/data/logs" \
        ${backup_bind[@]+"${backup_bind[@]}"} \
        "${SIF:-$INSTALL_DIR/app.sif}" "$@"
}

run_migrations() {
    info "마이그레이션 적용"
    in_container sh -c 'cd /opt/app/backend && /opt/app/venv/bin/python -m alembic upgrade head'
}

run_notices() {
    # 판마다 실려 온 업데이트 안내(backend/seeds/notices) → 공지 **초안**. 관리자가 공지 화면에서
    # 읽고 발행한다(「초안 모두 발행」). 넣은 적 있는 키는 다시 안 넣는다 — 지운 초안도.
    # **실패해도 배포를 세우지 않는다** — 안내가 비는 것은 불편이지 장애가 아니다.
    info "업데이트 안내 → 공지 초안"
    in_container sh -c 'cd /opt/app/backend && /opt/app/venv/bin/python scripts/import_notices.py' \
        || warn "업데이트 안내를 공지로 넣지 못했습니다 — 서비스는 계속합니다. 나중에 다시 배포하면 다시 시도합니다."
}

# ───────────────────────── update 의 안전장치 ─────────────────────────
# SP 의 deploy.sh 에서 들였다(SP 2026-11-08 · 11-28 점검, CompCore 2026-12-08). update 는 서비스를
# 내린 뒤 SIF 를 갈고 마이그레이션한다. 예전에는 그 사이에서 실패하면 **서비스가 내려간 채** 멈췄고,
# 다시 켠 뒤에도 `health_check || true` 라 기동하다 죽는 판도 「[OK] 갱신 완료」 를 찍었다. 그래서
#   1) 내리기 **전에** — 지금 깔린 판을 읽어 판이 내려가면 멈추고(ALLOW_DOWNGRADE=1 이면 통과), 새 SIF 를
#      옆(app.sif.new)에 놓고, 그 이미지가 지금 DB 의 리비전을 아는지 본다. 여기서 실패하면 서비스는
#      그대로 돈다.
#   2) 내린 **뒤에** 실패하면 — 직전 SIF 로 되돌리고 다시 켠다(`update_rollback`). 마이그레이션은 한
#      트랜잭션이라 실패했으면 DB 는 그대로다.
#   3) 내리기 **전에** — 이 설치의 타이머(동기화 · 지표 · 백업 · 청소)를 멈추고, 마이그레이션이 있으면 도는
#      것이 끝나기를 기다린다(`update_pause_timers` · `update_wait_jobs`). 03:00 백업의 pg_dump 가 표마다
#      AccessShareLock 을 쥔 채 돌면 마이그레이션의 ALTER TABLE 이 그 뒤에서 서비스를 내린 채 기다린다.
#      마이그레이션도 잠금을 60초까지만 기다린다(`migrations/env.py` 의 lock_timeout) — 넘으면 실패해 2) 로.
#      멈춘 타이머는 **끝나는 모든 길에서** 되살린다(`update_on_exit` — 성공 · 실패 · Ctrl-C · SIGTERM · ssh 끊김).
#   4) 다시 켠 뒤 **준비됨(/api/health/ready)이 설 때까지** 되돌리기를 쥔다.
UPDATE_DOWN=0          # 서비스를 내렸고 아직 준비됨을 못 봤다
UPDATE_FROM=""         # 지금 깔린 판(update_preflight 가 읽는다)
UPDATE_PREV_MOVED=0    # 직전 SIF 를 app.sif.prev 로 옮겼다
UPDATE_MIGRATIONS=""   # 이번 갱신에 마이그레이션이 있나(0 · 1) — 모르면 빈 값
UPDATE_MIGRATED=0      # 마이그레이션을 적용했다(되돌려도 DB 는 새 구조)
UPDATE_PAUSED_TIMERS=()  # update 가 멈춘 타이머(다시 켤 것)

# 지금 깔린 판 — 깔린 SIF 가 들고 있는 BUILD_INFO(`/api/health` 의 version 과 같다). 앱이 꺼져 있어도 읽는다.
installed_version() {
    [[ -f "$INSTALL_DIR/app.sif" ]] || return 0
    as_op apptainer exec "$INSTALL_DIR/app.sif" sed -n 's|^version=||p' /opt/app/BUILD_INFO.txt \
        2>/dev/null | tail -n1 || true
}

# 판이 내려가나 — $1 지금 판, $2 번들 판(`sort -V`). 같으면 다시 까는 것이고, 모르면 막지 않는다.
is_downgrade() {
    [[ -n "$1" && -n "$2" && "$1" != "$2" ]] || return 1
    [[ "$(printf '%s\n%s\n' "$1" "$2" | sort -V | tail -n1)" == "$1" ]]
}

update_preflight() {
    UPDATE_FROM="$(installed_version)"
    if is_downgrade "$UPDATE_FROM" "$VERSION"; then
        [[ "${ALLOW_DOWNGRADE:-0}" == "1" ]] || err "판이 내려갑니다: 지금 $UPDATE_FROM → 이 번들 $VERSION — 옛 번들 폴더에서 친 것 아닌가요? 서비스는 그대로 돌고 있습니다. 정말 내리려면: sudo ALLOW_DOWNGRADE=1 APP_SLUG=$APP_SLUG ./deploy.sh update (DB 는 내려가지 않는다 — 그사이 DB 구조가 바뀌었으면 아래 확인에서 멈춘다)"
        warn "판을 내립니다: $UPDATE_FROM → $VERSION (ALLOW_DOWNGRADE=1)"
    fi
    [[ -f "$HERE/app.sif" ]] || err "app.sif 가 $HERE 에 없습니다 (릴리스 번들에서 실행하세요)"
    info "새 SIF 를 옆에 놓기 → $INSTALL_DIR/app.sif.new (서비스는 돌고 있다)"
    install -o "$OPERATOR" -g "$OPERATOR" -m 644 "$HERE/app.sif" "$INSTALL_DIR/app.sif.new"
    info "새 판($VERSION)이 지금 DB 를 아는지 확인"
    local said current head
    if ! said="$(SIF="$INSTALL_DIR/app.sif.new" in_container sh -c \
        'cd /opt/app/backend && /opt/app/venv/bin/python -m alembic current' 2>&1)"; then
        rm -f "$INSTALL_DIR/app.sif.new"
        err "이 번들($VERSION)로는 지금 DB 를 열 수 없습니다 — 서비스는 그대로 돌고 있습니다. DB 가 이 번들보다 앞선 판으로 올라가 있으면 그 판의 번들 폴더에서 치세요. 마지막 줄: $(printf '%s\n' "$said" | tail -n1)"
    fi
    # **이번 갱신에 마이그레이션이 있나** — 지금 DB 의 판과 새 이미지의 머리를 견준다(서버는 판을 건너뛰어
    # 온다). 없으면 도는 주기 일을 기다리지 않는다(잠그는 문장이 없다). 모르면 있는 것으로 본다.
    current="$(printf '%s\n' "$said" | grep -oE '^[0-9]{4}_[A-Za-z0-9_]+' | tail -n1 || true)"
    head="$(SIF="$INSTALL_DIR/app.sif.new" in_container sh -c \
        'cd /opt/app/backend && /opt/app/venv/bin/python -m alembic heads' 2>/dev/null \
        | grep -oE '^[0-9]{4}_[A-Za-z0-9_]+' | tail -n1 || true)"
    if [[ -n "$current" && "$current" == "$head" ]]; then
        UPDATE_MIGRATIONS=0
        info "DB 마이그레이션: 없음 — 이번 갱신은 DB 구조를 안 바꿉니다(지금 $current)"
    elif [[ -n "$current" && -n "$head" ]]; then
        UPDATE_MIGRATIONS=1
        info "DB 마이그레이션: 있음 — 지금 $current → $head. 다시 켜기 전에 적용합니다. 그 뒤 앞 판 이미지로 되돌려도 DB 는 새 구조 그대로입니다"
    else
        warn "이번 갱신의 마이그레이션을 세지 못했습니다 — 있는 것으로 보고 갑니다"
    fi
}

# 이 설치의 주기 일 — 타이머로 도는 oneshot 서비스(이름 = <이름>.service · <이름>.timer).
update_timer_names() {
    printf '%s\n' "$SYNC_SERVICE_NAME" "$METRICS_SERVICE_NAME" "$BACKUP_SERVICE_NAME" \
        "$CLEANUP_SERVICE_NAME"
}

# 켜져 있는 타이머를 멈추고 기억한다 — 다시 켠 뒤(되돌린 뒤에도) `update_resume_timers` 가 되살린다.
update_pause_timers() {
    local one
    UPDATE_PAUSED_TIMERS=()
    while read -r one; do
        [[ -n "$one" ]] || continue
        [[ "$(systemctl is-active "$one.timer" 2>/dev/null || true)" == "active" ]] || continue
        systemctl stop "$one.timer" && UPDATE_PAUSED_TIMERS+=("$one")
    done < <(update_timer_names)
    if (( ${#UPDATE_PAUSED_TIMERS[@]} )); then
        info "타이머를 잠시 멈춤(다시 켠 뒤 되살린다): ${UPDATE_PAUSED_TIMERS[*]}"
    fi
    return 0
}

# 멈춘 타이머를 되살린다 — **그사이 끈(disable) 것은 켜지 않는다**(setup_* 가 설정을 따라 끈 것이다).
update_resume_timers() {
    local one
    for one in ${UPDATE_PAUSED_TIMERS[@]+"${UPDATE_PAUSED_TIMERS[@]}"}; do
        [[ "$(systemctl is-enabled "$one.timer" 2>/dev/null || true)" == "enabled" ]] || continue
        systemctl start "$one.timer" 2>/dev/null \
            || warn "$one.timer 를 다시 켜지 못했습니다 — sudo systemctl start $one.timer"
    done
    UPDATE_PAUSED_TIMERS=()
    return 0
}

# 주기 일이 **지금 돌고 있으면** 끝나기를 기다린다(UPDATE_WAIT_SECONDS, 기본 300초) — 마이그레이션이 없으면
# 안 기다린다(잠그는 문장이 없다). 끝나지 않으면 타이머를 되살리고 **내리기 전에** 멈춘다(서비스는 그대로).
update_wait_jobs() {
    [[ "$UPDATE_MIGRATIONS" == "0" ]] && return 0
    local limit="${UPDATE_WAIT_SECONDS:-300}" waited=0 one state busy=()
    while :; do
        busy=()
        while read -r one; do
            [[ -n "$one" ]] || continue
            state="$(systemctl is-active "$one.service" 2>/dev/null || true)"
            [[ "$state" == "active" || "$state" == "activating" || "$state" == "reloading" ]] && busy+=("$one")
        done < <(update_timer_names)
        (( ${#busy[@]} )) || return 0
        if (( waited >= limit )); then
            update_resume_timers
            rm -f "$INSTALL_DIR/app.sif.new"
            err "지금 ${busy[*]} 이(가) 돌고 있습니다(${limit}초 기다림) — DB 를 쥔 채로는 마이그레이션이 잠금을 기다리다 멈춥니다. 서비스는 그대로 돌고 있습니다. 끝난 뒤 다시 치거나, 멈춘 뒤 치세요: sudo systemctl stop ${busy[*]/%/.service}  (더 기다리려면 sudo UPDATE_WAIT_SECONDS=<초> ./deploy.sh update)"
        fi
        (( waited == 0 )) && info "도는 일이 끝나기를 기다립니다(최대 ${limit}초): ${busy[*]}"
        sleep 5
        waited=$((waited + 5))
    done
}

# 직전 SIF 를 남기고 새 SIF 로 간다. **같은 판을 다시 까는 것이면 app.sif.prev 를 덮지 않는다** —
# 연달아 두 번 쳐도 그 앞 판으로 되돌릴 자리가 남는다.
swap_sif() {
    if [[ -f "$INSTALL_DIR/app.sif" && ( -z "$UPDATE_FROM" || "$UPDATE_FROM" != "$VERSION" ) ]]; then
        info "직전 SIF 보관 → app.sif.prev"
        mv -f "$INSTALL_DIR/app.sif" "$INSTALL_DIR/app.sif.prev"
        UPDATE_PREV_MOVED=1
    fi
    mv -f "$INSTALL_DIR/app.sif.new" "$INSTALL_DIR/app.sif"
}

# 서비스를 내린 뒤 실패하면(EXIT 덫) — 직전 SIF 로 되돌리고 다시 켠다. 성공한 뒤에는 아무것도 안 한다.
update_rollback() {
    local code="${1:-$?}"  # update_on_exit 가 넘긴다 — 덫으로 바로 불리면 $?
    [[ $UPDATE_DOWN -eq 1 && $code -ne 0 ]] || return 0
    UPDATE_DOWN=0
    warn "갱신이 서비스를 내린 뒤 실패했습니다 — 직전 판${UPDATE_FROM:+($UPDATE_FROM)}으로 되돌리고 다시 켭니다"
    if [[ $UPDATE_PREV_MOVED -eq 1 && -f "$INSTALL_DIR/app.sif.prev" ]]; then
        mv -f "$INSTALL_DIR/app.sif.prev" "$INSTALL_DIR/app.sif"
    fi
    rm -f "$INSTALL_DIR/app.sif.new"
    systemctl stop "$SERVICE_NAME" 2>/dev/null || true  # 새 판이 떠 있었으면(준비됨을 못 봤다) 내린다
    systemctl start "$SERVICE_NAME" || warn "$SERVICE_NAME 을 다시 켜지 못했습니다 — journalctl -u $SERVICE_NAME -n 50"
    # 꺼 둔 워커(대기 서버)는 켜지 않는다.
    [[ "${WORKER_ENABLED:-1}" == "1" ]] && { systemctl start "$WORKER_SERVICE_NAME" 2>/dev/null || true; }
    update_resume_timers
    health_check >/dev/null || warn "되돌린 판도 아직 준비되지 않았습니다 — sudo ./deploy.sh status · journalctl -u $SERVICE_NAME -n 50"
    if (( UPDATE_MIGRATED )); then
        warn "되돌렸습니다. **마이그레이션은 적용된 채입니다** — 옛 판이 새 DB 구조 위에서 돕니다(칸 · 표를 더한 것은 대개 괜찮다). 위의 오류를 고친 뒤 다시 update 하세요."
    else
        warn "되돌렸습니다. 마이그레이션은 한 트랜잭션이라 실패했으면 DB 는 그대로입니다 — 위의 오류를 고친 뒤 다시 update 하세요. 「lock timeout」 으로 멈췄으면 다른 접속(백업의 pg_dump · 긴 작업 · 이중화의 상대 서버)이 표를 쥐고 있던 것입니다 — 그것이 끝난 뒤 다시 치세요."
    fi
    exit "$code"
}

# update 가 끝나는 **모든 길**(성공 · 실패 · Ctrl-C · SIGTERM · ssh 끊김)에서 — 서비스를 내린 뒤 실패했으면
# 되돌리고(update_rollback), 어느 길이든 멈춘 타이머를 되살린다. 덫 안에서는 멈추지 않는다(set +e) — ssh 가
# 끊겨 글을 못 찍어도 되살리기는 끝까지 간다.
update_on_exit() {
    local code=$?
    set +e
    trap - INT TERM HUP
    update_rollback "$code"
    update_resume_timers
    exit "$code"
}

# 덫을 건다 — 타이머를 멈추기 **전에.** 신호는 exit 로 바꿔 EXIT 덫이 돌게 한다(130 · 143 · 129).
update_arm_exit() {
    trap update_on_exit EXIT
    trap 'exit 130' INT
    trap 'exit 143' TERM
    trap 'exit 129' HUP
}

run_seed() {
    # 뿌리 부서와 관리자 계정. **이것 없이는 아무도 로그인할 수 없다** —
    # 가입은 승인이 필요한데 승인할 사람이 없기 때문이다. 멱등하다.
    info "설치 시드 (이미 있으면 건드리지 않음)"
    in_container sh -c 'cd /opt/app/backend && /opt/app/venv/bin/python scripts/seed_install.py'
}

# 유닛 템플릿의 자리표시 — 세 유닛(앱 · 동기화 · 백업)이 같은 경로를 본다.
# 백업 폴더가 없으면 그 --bind 줄을 통째로 뺀다(apptainer 는 없는 원본을 거부한다).
render_unit_paths() {  # $1=template
    # 줄 끝의 '\' 가 다음 줄로 잇는다 — 빈 줄로 두면 거기서 명령이 끊기므로 줄을 아예 지운다.
    local backup_sed doe_sed
    if [[ -n "$BACKUP_HOST_DIR" ]]; then
        backup_sed="s|^@@BACKUP_BIND@@.*|    --bind $BACKUP_HOST_DIR:/data/backup \\\\|"
    else
        backup_sed='/^@@BACKUP_BIND@@/d'
    fi
    if [[ -n "$DOE_HOST_DIR" ]]; then
        doe_sed="s|^@@DOE_BIND@@.*|    --bind $DOE_HOST_DIR:/data/doe-export \\\\|"
    else
        doe_sed='/^@@DOE_BIND@@/d'
    fi
    sed -e "s|@@USER@@|$OPERATOR|g" \
        -e "s|@@INSTALL_DIR@@|$INSTALL_DIR|g" \
        -e "s|@@APP_NAME@@|$APP_NAME|g" \
        -e "s|@@APP_SLUG@@|$APP_SLUG|g" \
        -e "s|@@ENV_FILE@@|$ENV_FILE|g" \
        -e "s|@@FILESTORE_DIR@@|$FILESTORE_HOST_DIR|g" \
        -e "s|@@LOG_DIR@@|$LOG_HOST_DIR|g" \
        -e "s|@@BACKUP_DIR@@|${BACKUP_HOST_DIR:-}|g" \
        -e "$backup_sed" \
        -e "$doe_sed" \
        "$1"
}

render_service_unit() {
    [[ -f "$HERE/app.service.template" ]] || err "app.service.template 이 $HERE 에 없습니다"
    info "systemd 유닛 렌더 → $SERVICE_UNIT"
    render_unit_paths "$HERE/app.service.template" > "$SERVICE_UNIT"
    chmod 644 "$SERVICE_UNIT"
    systemctl daemon-reload
}

# ── MCP 서버 (선택) — 별도 venv + systemd. 실패는 전부 비치명적(백엔드 배포 무관). ──
render_mcp_service_unit() {
    [[ -f "$HERE/mcp.service.template" ]] \
        || { warn "mcp.service.template 없음 — MCP 유닛 건너뜀"; return 1; }
    info "MCP systemd 유닛 렌더 → $MCP_SERVICE_UNIT"
    sed -e "s|@@USER@@|$OPERATOR|g" \
        -e "s|@@INSTALL_DIR@@|$INSTALL_DIR|g" \
        -e "s|@@APP_NAME@@|$APP_NAME|g" \
        -e "s|@@APP_SLUG@@|$APP_SLUG|g" \
        -e "s|@@API_BASE@@|$MCP_API_BASE|g" \
        -e "s|@@MCP_HOST@@|$MCP_HOST|g" \
        -e "s|@@MCP_PORT@@|$MCP_PORT|g" \
        -e "s|@@MCP_ALLOWED_HOSTS@@|$MCP_ALLOWED_HOSTS|g" \
        -e "s|@@APP_SLUG@@|$APP_SLUG|g" \
        "$HERE/mcp.service.template" > "$MCP_SERVICE_UNIT"
    chmod 644 "$MCP_SERVICE_UNIT"
    systemctl daemon-reload
}

setup_mcp() {
    [[ "$MCP_ENABLED" == "1" ]] || { info "MCP 비활성(MCP_ENABLED=0) — 건너뜀"; return 0; }
    [[ -d "$HERE/mcp_server" ]] || { warn "번들에 mcp_server/ 없음 — MCP 건너뜀"; return 0; }

    info "MCP 서버 설치 (별도 venv + systemd)"
    local md="$INSTALL_DIR/mcp_server"

    # 1) 소스 배치
    as_op mkdir -p "$md"
    # 파이썬 파일은 **번들에 든 것 전부** — server.py 가 옆 파일(ontology · ontology_links …)을
    # import 한다. 이름을 하나씩 적었더니 기준정보 도구를 더한 판(v0.16.0 ~ v0.16.4)에서 둘이
    # 빠져, 운영 MCP 가 뜨자마자 죽고 되살아나기를 되풀이했다(2026-10-23). 무엇을 싣나는
    # build_bundle.sh 가 정하고, release.yml 의 「번들이 온전한가」 가 지킨다.
    local py
    for py in "$HERE"/mcp_server/*.py; do
        [[ -f "$py" ]] || continue
        install -o "$OPERATOR" -g "$OPERATOR" -m 644 "$py" "$md/$(basename "$py")"
    done
    # 사용 가이드 — get_guide 가 읽는 본문. server.py 옆 guide/ 에 있어야 한다.
    # 이게 빠지면 get_guide 가 "가이드를 읽을 수 없습니다" 를 돌려주고, AI 는
    # 도구 설명만으로 일하게 된다(치명적이진 않지만 품질이 떨어진다).
    if [[ -d "$HERE/mcp_server/guide" ]]; then
        as_op mkdir -p "$md/guide"
        as_op cp -r "$HERE/mcp_server/guide/." "$md/guide/"
    fi
    install -o "$OPERATOR" -g "$OPERATOR" -m 644 "$HERE/mcp_server/requirements.txt" "$md/requirements.txt"
    [[ -f "$HERE/mcp_server/README.md" ]] \
        && install -o "$OPERATOR" -g "$OPERATOR" -m 644 "$HERE/mcp_server/README.md" "$md/README.md" || true

    # 2) venv 없으면 생성
    if [[ ! -x "$md/venv/bin/python" ]]; then
        info "MCP venv 생성: $md/venv"
        if ! as_op python3 -m venv "$md/venv"; then
            warn "python3 -m venv 실패('python3-venv' 설치 필요?) — MCP 미설치(백엔드 영향 없음)"; return 0
        fi
    fi

    # 3) 의존성 설치 — 동봉 휠 우선(오프라인), 없으면 온라인 시도
    local pip="$md/venv/bin/pip"
    if [[ -d "$HERE/mcp_server/wheels" ]]; then
        as_op rm -rf "$md/wheels"
        as_op cp -r "$HERE/mcp_server/wheels" "$md/wheels"   # 재실행 안전(중첩 방지)
        info "MCP 의존성 설치 (오프라인 휠)"
        if ! as_op "$pip" install -q --no-index --find-links "$md/wheels" -r "$md/requirements.txt"; then
            warn "오프라인 휠 설치 실패 — MCP 미설치. 수동: cd $md && ./venv/bin/pip install --no-index --find-links wheels -r requirements.txt"; return 0
        fi
    else
        info "MCP 의존성 설치 (온라인 pip — 휠 미동봉)"
        if ! as_op "$pip" install -q -r "$md/requirements.txt"; then
            warn "pip 설치 실패(폐쇄망?). 백엔드 배포는 정상. 수동 설치 후 'systemctl restart $MCP_SERVICE_NAME'"; return 0
        fi
    fi

    # 4) **뜨는지 먼저 본다** — 못 불러오면(빠진 파일 · 의존성) systemd 가 죽고 되살리기를 끝없이
    #    되풀이하고, 까닭은 journal 에만 남는다. 불러오기만 하고(포트를 열지 않는다) 안 되면 기동하지
    #    않고 까닭을 말한다 — 백엔드 배포는 그대로 끝난다.
    local why
    if ! why=$(as_op env -C "$md" timeout 60 "$md/venv/bin/python" -c "import server" 2>&1); then
        warn "MCP 서버를 불러오지 못해 기동하지 않습니다(백엔드 영향 없음): $(tail -n 3 <<<"$why")"
        return 0
    fi

    # 5) 유닛 렌더 + 기동
    render_mcp_service_unit || return 0
    systemctl enable "$MCP_SERVICE_NAME" >/dev/null 2>&1 || true
    systemctl restart "$MCP_SERVICE_NAME" \
        || warn "MCP 서비스 기동 실패 — 'journalctl -u $MCP_SERVICE_NAME' 확인"
    info "MCP 서버: http://$MCP_HOST:$MCP_PORT/mcp  → 백엔드 $MCP_API_BASE"
}

# ── 작업 워커 — 같은 SIF 재사용. **치명적이다**: 없으면 파일 가져오기가 안 돈다. ──
setup_worker() {
    [[ -f "$HERE/worker.service.template" ]] || err "worker.service.template 없음 — 번들이 깨졌습니다"
    info "작업 워커 렌더 → $WORKER_SERVICE_UNIT"
    render_unit_paths "$HERE/worker.service.template" > "$WORKER_SERVICE_UNIT"
    chmod 644 "$WORKER_SERVICE_UNIT"
    systemctl daemon-reload
    if [[ "$WORKER_ENABLED" != "1" ]]; then
        # 유닛은 깔아 둔다 — 전환하는 날 `worker on` 한 줄로 뜨게.
        systemctl disable --now "$WORKER_SERVICE_NAME" >/dev/null 2>&1 || true
        info "작업 워커: 끔 — 대기(클론) 서버. 이 서버가 일을 받게 되면: sudo ./deploy.sh worker on"
        return 0
    fi
    systemctl enable "$WORKER_SERVICE_NAME" >/dev/null 2>&1 || true
    systemctl restart "$WORKER_SERVICE_NAME" \
        || warn "작업 워커 기동 실패 — 'journalctl -u $WORKER_SERVICE_NAME' 확인. 파일 가져오기가 「대기」 에 머뭅니다"
}

# ── 동기화 타이머 — 같은 SIF 재사용, 별도 venv 없음. 비치명적. ──
setup_sync_timer() {
    [[ "$SYNC_ENABLED" == "1" ]] || { info "동기화 타이머 비활성(SYNC_ENABLED=0) — 건너뜀"; return 0; }
    [[ -f "$HERE/sync.service.template" && -f "$HERE/sync.timer.template" ]] \
        || { warn "sync.*.template 없음 — 동기화 타이머 건너뜀"; return 0; }
    info "동기화 타이머 렌더 → $SYNC_TIMER_UNIT"
    render_unit_paths "$HERE/sync.service.template" > "$SYNC_SERVICE_UNIT"
    sed -e "s|@@APP_NAME@@|$APP_NAME|g" "$HERE/sync.timer.template" > "$SYNC_TIMER_UNIT"
    chmod 644 "$SYNC_SERVICE_UNIT" "$SYNC_TIMER_UNIT"
    systemctl daemon-reload
    systemctl enable --now "${SYNC_SERVICE_NAME}.timer" >/dev/null 2>&1 \
        || warn "동기화 타이머 기동 실패 — 'systemctl status ${SYNC_SERVICE_NAME}.timer' 확인"
    info "동기화 타이머: 5분마다 차례가 된 데이터 소스를 돌립니다 (journalctl -u $SYNC_SERVICE_NAME)"
}

# ── 지표 타이머 — 같은 SIF 재사용. 매시간 차례가 된 지표를 작업으로 넣는다. 비치명적. ──
setup_metrics_timer() {
    [[ "$METRICS_ENABLED" == "1" ]] || { info "지표 타이머 비활성(METRICS_ENABLED=0) — 건너뜀"; return 0; }
    [[ -f "$HERE/metrics.service.template" && -f "$HERE/metrics.timer.template" ]] \
        || { warn "metrics.*.template 없음 — 지표 타이머 건너뜀"; return 0; }
    info "지표 타이머 렌더 → $METRICS_TIMER_UNIT"
    render_unit_paths "$HERE/metrics.service.template" > "$METRICS_SERVICE_UNIT"
    sed -e "s|@@APP_NAME@@|$APP_NAME|g" "$HERE/metrics.timer.template" > "$METRICS_TIMER_UNIT"
    chmod 644 "$METRICS_SERVICE_UNIT" "$METRICS_TIMER_UNIT"
    systemctl daemon-reload
    systemctl enable --now "${METRICS_SERVICE_NAME}.timer" >/dev/null 2>&1 \
        || warn "지표 타이머 기동 실패 — 'systemctl status ${METRICS_SERVICE_NAME}.timer' 확인"
    info "지표 타이머: 매시간 차례가 된 지표를 다시 셉니다 — 「매일 밤」 은 2시대 (journalctl -u $METRICS_SERVICE_NAME)"
}

# ── 백업 타이머 — 백업 폴더를 알 때만. 이중화면 두 서버 모두 걸리고, backup.sh 가 「오늘
# 것이 이미 있으면」 건너뛴다(한 대가 죽어도 다른 대가 받는다). ──
BACKUP_SERVICE_NAME="${APP_SLUG}-backup"
BACKUP_SERVICE_UNIT="/etc/systemd/system/${BACKUP_SERVICE_NAME}.service"
BACKUP_TIMER_UNIT="/etc/systemd/system/${BACKUP_SERVICE_NAME}.timer"
setup_backup_timer() {
    [[ -n "$BACKUP_HOST_DIR" ]] || return 0
    [[ -f "$HERE/backup.service.template" && -f "$HERE/backup.timer.template" ]] \
        || { warn "backup.*.template 없음 — 백업 타이머 건너뜀"; return 0; }
    install -o "$OPERATOR" -g "$OPERATOR" -m 755 "$HERE/backup.sh" "$INSTALL_DIR/backup.sh"
    install -o "$OPERATOR" -g "$OPERATOR" -m 755 "$HERE/restore.sh" "$INSTALL_DIR/restore.sh"
    # 두 서버가 같은 시각에 같은 덤프를 받지 않게 — 대기(backup) 서버는 30분 뒤.
    local at="03:00"; [[ "$HA_ROLE" == "backup" ]] && at="03:30"
    info "백업 타이머 렌더 → $BACKUP_TIMER_UNIT (매일 $at → $BACKUP_HOST_DIR)"
    render_unit_paths "$HERE/backup.service.template" > "$BACKUP_SERVICE_UNIT"
    sed -e "s|@@APP_NAME@@|$APP_NAME|g" -e "s|@@AT@@|$at|g" "$HERE/backup.timer.template" > "$BACKUP_TIMER_UNIT"
    chmod 644 "$BACKUP_SERVICE_UNIT" "$BACKUP_TIMER_UNIT"
    systemctl daemon-reload
    systemctl enable --now "${BACKUP_SERVICE_NAME}.timer" >/dev/null 2>&1 \
        || warn "백업 타이머 기동 실패 — 'systemctl status ${BACKUP_SERVICE_NAME}.timer' 확인"
}

# ── 실험계획 폴더 청소 타이머 — 두 폴더의 기한 지난 **파일만** 치운다. 스터디 · 설계점 ·
# 레시피 스냅샷은 DB 에 남고 「다시 만들기」 가 되살리므로 되돌릴 수 없는 일이 아니다.
# 이중화면 두 서버 모두 걸려도 된다(지울 것이 없으면 아무 일도 안 한다). 비치명적. ──
CLEANUP_SERVICE_NAME="${APP_SLUG}-cleanup"
CLEANUP_SERVICE_UNIT="/etc/systemd/system/${CLEANUP_SERVICE_NAME}.service"
CLEANUP_TIMER_UNIT="/etc/systemd/system/${CLEANUP_SERVICE_NAME}.timer"
setup_cleanup_timer() {
    [[ -f "$HERE/cleanup.service.template" && -f "$HERE/cleanup.timer.template" ]] \
        || { warn "cleanup.*.template 없음 — 청소 타이머 건너뜀"; return 0; }
    # 백업(03:00/03:30)이 끝난 뒤에 — 지워질 폴더도 그날 백업에는 한 번 들어가게.
    local at="04:10"; [[ "$HA_ROLE" == "backup" ]] && at="04:40"
    info "청소 타이머 렌더 → $CLEANUP_TIMER_UNIT (매일 $at)"
    render_unit_paths "$HERE/cleanup.service.template" > "$CLEANUP_SERVICE_UNIT"
    sed -e "s|@@APP_NAME@@|$APP_NAME|g" -e "s|@@AT@@|$at|g" "$HERE/cleanup.timer.template" > "$CLEANUP_TIMER_UNIT"
    chmod 644 "$CLEANUP_SERVICE_UNIT" "$CLEANUP_TIMER_UNIT"
    systemctl daemon-reload
    if [[ "$WORKER_ENABLED" != "1" ]]; then
        # 워커와 짝이다. 대기 서버의 청소는 자기 반쪽 filestore 를 보고 「공유 폴더를 치웠다」 를
        # DB(주 서버의 것)에 적는다 — 해석이 아직 읽는 폴더의 기록이 지워진다.
        systemctl disable --now "${CLEANUP_SERVICE_NAME}.timer" >/dev/null 2>&1 || true
        info "청소 타이머: 끔 — 워커와 함께(대기 서버)"
        return 0
    fi
    systemctl enable --now "${CLEANUP_SERVICE_NAME}.timer" >/dev/null 2>&1 \
        || warn "청소 타이머 기동 실패 — 'systemctl status ${CLEANUP_SERVICE_NAME}.timer' 확인"
    info "청소 타이머: 매일 $at, 기한 지난 실험계획 폴더의 파일만 (journalctl -u $CLEANUP_SERVICE_NAME)"
}

# ── 실험계획 공유 폴더 — **쓸 수 있는지 지금 본다.** 못 쓰면 그 사실은 사람이 설계점 48개를
# 만들려는 날에야 드러난다(앱이 미리 보고 거절하지만, 그때는 이미 배포가 끝난 뒤다). ──
check_doe_dir() {
    [[ -n "$DOE_HOST_DIR" ]] || {
        warn "실험계획 공유 폴더를 안 정했습니다 — DOE 는 만들어지지만 해석으로 「보내기」 가 막힙니다.
      정하려면: sudo DOE_HOST_DIR=/mnt/share/CompCore ./deploy.sh update (이미 만든 것도 그 뒤 보낼 수 있습니다)"
        return 0
    }
    local probe="$DOE_HOST_DIR/.deploy-write-test"
    if as_op sh -c "touch '$probe' && rm -f '$probe'" 2>/dev/null; then
        info "실험계획 공유 폴더 쓰기 확인: $DOE_HOST_DIR"
    else
        warn "실험계획 공유 폴더에 못 씁니다: $DOE_HOST_DIR (계정 $OPERATOR)
      네트워크 마운트면 uid/gid 옵션을 보세요 — 이대로면 「보내기」 가 거절됩니다."
    fi
}

health_check() {
    # 기동 직후에는 아직 안 뜬다 — **넉넉히 기다린다**(기본 60초). 첫 기동은 워커마다 CAD
    # 엔진(OCP)을 불러와 10초를 넘기곤 해서, 10초만 기다리던 때는 멀쩡한데도 「응답하지
    # 않습니다」 가 찍혔다(v0.3.0 설치에서 실측). `status` 는 짧게 묻는다(인자 3).
    # **준비됨(/api/health/ready)을 본다**(SP ADR 0077) — 살아 있음(/api/health)은 DB 가 끊겼거나
    # 마이그레이션이 덜 올라가도 200 이라, 여기가 「응답함」 이라 말하고 사람은 화면의 500 으로
    # 먼저 알았다. 503 이면 본문(무엇이 아닌지)을 보인다. 준비됨이 없는 옛 판(되돌린 SIF — 404)이면
    # 살아 있음으로 본다.
    local base="http://127.0.0.1:$APP_PORT/api/health" got code body last="" tries="${1:-60}"
    for _ in $(seq 1 "$tries"); do
        got="$(curl -sS --max-time 4 -w $'\n%{http_code}' "$base/ready" 2>/dev/null)" || got=""
        code="${got##*$'\n'}"
        body="${got%$'\n'*}"
        case "$code" in
            200) echo "$body"; return 0 ;;
            404) if curl -fsS --max-time 2 "$base" 2>/dev/null; then echo; return 0; fi ;;
            503) last="$body" ;;
        esac
        sleep 1
    done
    if [[ -n "$last" ]]; then
        warn "앱은 응답하지만 준비되지 않았습니다(503): $last"
    else
        warn "$base/ready 가 ${tries}초 동안 응답하지 않습니다 — journalctl -u $SERVICE_NAME -n 50"
    fi
    return 1
}

# ───────────────────────── 명령 ─────────────────────────
units_of() {
    # **한 플랫폼은 유닛 하나가 아니다** — 앱 · 작업 워커 · MCP 가 같이 산다. `.env` 를
    # 고치고 앱만 재시작하면 워커와 MCP 는 옛 설정으로 남고, 그 사실은 형상이 엉뚱한
    # 자리에 떨어지거나 AI 쪽만 안 되는 것으로 한참 뒤에 드러난다.
    #
    # `$ETC` 는 `render` 가 root 없이 결과를 보여 줄 때 쓰는 접두어다 — 운영에서는 비어
    # 있어 실제 경로다.
    local list=("$SERVICE_NAME")
    # 꺼 둔 워커(대기 서버)는 넣지 않는다 — `restart` 한 번에 다시 살아나 주 서버의 작업을 집는다.
    [[ -f "$ETC$WORKER_SERVICE_UNIT" && "$WORKER_ENABLED" == "1" ]] && list+=("$WORKER_SERVICE_NAME")
    [[ -f "$ETC$MCP_SERVICE_UNIT" ]] && list+=("$MCP_SERVICE_NAME")
    printf '%s\n' "${list[@]}"
}

cmd_worker() {  # $1 = on|off — 이 서버의 작업 워커 · 청소 타이머를 켜고 끈다. 기억한다.
    case "${1:-}" in
        on)  WORKER_ENABLED=1 ;;
        off) WORKER_ENABLED=0 ;;
        *)   echo "작업 워커: $( [[ "$WORKER_ENABLED" == "1" ]] && echo 켬 || echo '끔 (대기 서버)' )"
             echo "  바꾸려면: sudo ./deploy.sh worker on|off"; return 0 ;;
    esac
    if [[ "$WORKER_ENABLED" == "1" && "$HA_ROLE" == "backup" ]] && ! shared_store; then
        warn "이 서버는 대기(backup)이고 작업물 폴더를 상대 서버와 함께 보지 않습니다.
      상대 서버의 워커가 아직 돌면 두 워커가 같은 DB 큐에서 집어 파일이 갈라집니다 — 상대 쪽을 먼저 끄세요:
        (상대 서버에서) sudo ./deploy.sh worker off"
    fi
    instance_save
    setup_worker
    setup_cleanup_timer || warn "청소 타이머 건너뜀(비치명적)"
}

cmd_units() {
    # **무엇을 껐다 켜는지 먼저 보여 준다.** root 없이도 볼 수 있어야 한다 — 「이 서버에
    # 뭐가 깔려 있지」 는 고치기 전에 묻는 물음이다.
    units_of
}

cmd_service() {  # $1 = start|stop|restart
    local action="$1" unit
    mapfile -t unit < <(units_of)
    info "$action: ${unit[*]}"
    systemctl "$action" "${unit[@]}"
    [[ "$action" == "stop" ]] && return 0
    health_check || warn "앱이 아직 응답하지 않습니다 — journalctl -u $SERVICE_NAME -n 50"
    return 0
}

cmd_prepare() {
    info "OS 패키지 설치 (postgresql-$PG_VERSION, python3-venv$( [[ -n "$HA_ROLE" ]] && echo ', keepalived' )$( [[ "$LB_MODE" == "local" ]] && echo ', nginx' ))"
    # python3-venv: MCP 서버가 별도 venv 로 돈다. 없으면 install 때 MCP 만 조용히
    # 건너뛰어지고, 그 사실은 Claude 를 붙이는 날에야 드러난다.
    # apptainer 는 여기 없다 — 기본 저장소에 없어서, 맨 끝 `ensure_apptainer` 가 따로 깐다.
    # **PostgreSQL 은 버전을 박아 깐다.** 두 서버의 버전이 다르면 복제가 안 된다 — 「postgresql」
    # 메타패키지는 OS 가 주는 것을 깔아 서버마다 달라질 수 있다.
    # keepalived 는 DB VIP 를 나중에 받아도 바로 켤 수 있게 이중화면 늘 깐다. nginx 는 우리가 LB 일 때만.
    local ha_pkgs=(); [[ -n "$HA_ROLE" ]] && ha_pkgs=(keepalived)
    [[ "$LB_MODE" == "local" ]] && ha_pkgs+=(nginx openssl)
    apt-get update
    apt-get install -y --no-install-recommends \
        "postgresql-$PG_VERSION" "postgresql-client-$PG_VERSION" postgresql-contrib \
        ca-certificates curl python3 python3-venv rsync ${ha_pkgs[@]+"${ha_pkgs[@]}"}

    info "postgresql 기동"
    systemctl enable postgresql
    systemctl start postgresql || warn "postgresql 이 뜨지 않았습니다 — 대기 서버라면 db-standby 뒤에 뜹니다"

    ensure_dirs

    if pg_in_recovery; then
        info "이 서버의 DB 는 대기(복제본) — 역할 · 데이터베이스는 주에서 만든 것이 넘어온다. 건너뜁니다."
        ensure_apptainer
        cat <<MSG

[OK] 대기 서버 준비 완료.  ($APP_NAME · 주 $PEER_IP)
  다음: sudo ./deploy.sh install
MSG
        return 0
    fi

    info "DB 역할 확인: $DB_USER"
    if ! sudo -u postgres psql -tAc "SELECT 1 FROM pg_roles WHERE rolname='$DB_USER'" | grep -q 1; then
        # 비밀번호는 .env 를 만들 때 돌린다 — 여기 값은 어디에도 안 쓰인다.
        sudo -u postgres psql -c "CREATE USER \"$DB_USER\" WITH PASSWORD 'placeholder-rotated-on-env-creation';"
        info "DB 역할 생성: $DB_USER"
    else
        info "DB 역할이 이미 있습니다: $DB_USER"
    fi

    info "데이터베이스 확인: $DB_NAME"
    if ! sudo -u postgres psql -tAc "SELECT 1 FROM pg_database WHERE datname='$DB_NAME'" | grep -q 1; then
        sudo -u postgres psql -c "CREATE DATABASE \"$DB_NAME\" OWNER \"$DB_USER\" ENCODING 'UTF8';"
        info "데이터베이스 생성: $DB_NAME"
    else
        info "데이터베이스가 이미 있습니다: $DB_NAME"
    fi

    # **맨 끝에 둔다.** PPA 에 닿지 않는 서버에서 여기서 멈춰도 DB·폴더는 이미 서 있고,
    # apptainer 만 따로 깐 뒤 prepare 를 다시 돌리면 된다(앞 단계는 멱등하다).
    ensure_apptainer

    cat <<MSG

[OK] 서버 준비 완료.  ($APP_NAME · DB $DB_NAME · 포트 $APP_PORT$( [[ -n "$HA_ROLE" ]] && echo " · 이중화 $HA_ROLE" ))
  다음: sudo ./deploy.sh install$( [[ "$HA_ROLE" == "master" ]] && printf '\n  이중화: sudo ./deploy.sh db-primary   (그 뒤 상대 서버에서 prepare → db-standby → install)' )
MSG
}

cmd_install() {
    [[ -f "$HERE/app.sif" ]] || err "app.sif 가 없습니다 — 릴리스 번들을 풀고 그 안에서 실행하세요"
    info "$APP_NAME ($APP_SLUG) $VERSION — 계정 $OPERATOR · 설치 경로 $INSTALL_DIR · 포트 $APP_PORT · 확장 ${EXTENSIONS:-없음}"

    ensure_dirs
    generate_env_if_missing
    sync_env_identity
    sync_env_paths
    place_sif
    run_migrations
    run_seed
    run_notices
    render_service_unit

    systemctl enable "$SERVICE_NAME"
    systemctl restart "$SERVICE_NAME"
    health_check || true

    setup_worker
    setup_mcp || warn "MCP 설정 건너뜀(비치명적)"
    setup_sync_timer || warn "동기화 타이머 건너뜀(비치명적)"
    setup_metrics_timer || warn "지표 타이머 건너뜀(비치명적)"
    setup_backup_timer || warn "백업 타이머 건너뜀(비치명적)"
    setup_cleanup_timer || warn "청소 타이머 건너뜀(비치명적)"
    setup_lb
    check_doe_dir

    cat <<MSG

[OK] 설치 완료.
  로그   : sudo journalctl -u $SERVICE_NAME -f
  워커   : sudo systemctl status $WORKER_SERVICE_NAME   (부품 평가 · 지그 생성 · 실험계획이 여기서 돈다)
  접속   : $( [[ -n "$HA_ROLE" ]] && echo "https://$PUBLIC_HOST/$APP_SLUG/  (직접: http://$SELF_IP:$APP_PORT/)" || echo "http://<서버주소>:$APP_PORT/" )
  자료   : 작업물 $FILESTORE_HOST_DIR · 설정 $ENV_FILE · 로그 $LOG_HOST_DIR$( [[ -n "$BACKUP_HOST_DIR" ]] && echo " · 백업 $BACKUP_HOST_DIR" )
  실험계획: ${DOE_HOST_DIR:-(안 정함 — 만들기는 되고 「보내기」 만 막힙니다. sudo DOE_HOST_DIR=<경로> ./deploy.sh update)}
  MCP    : sudo systemctl status $MCP_SERVICE_NAME   (Claude · Gemini 연동, 선택)

  위에 찍힌 관리자 임시 비밀번호는 **다시 표시되지 않습니다.**
  첫 로그인에서 변경이 강제됩니다.
MSG
}

cmd_update() {
    [[ -f "$HERE/app.sif" ]]     || err "app.sif 가 $HERE 에 없습니다"
    [[ -f "$ENV_FILE" ]] || err "$ENV_FILE 가 없습니다 — 먼저 install 하세요"
    info "$APP_NAME ($APP_SLUG) $VERSION — 포트 $APP_PORT · 확장 ${EXTENSIONS:-없음}"
    ensure_dirs
    sync_env_identity
    sync_env_paths
    # **내리기 전에** — 판이 내려가지 않나 · 새 SIF 를 옆에 놓고 · 그 이미지가 지금 DB 를 아나. 여기서
    # 멈추면 서비스는 그대로 돈다(위의 「update 의 안전장치」).
    update_preflight
    # 여기부터 끝나는 모든 길에서 멈춘 타이머를 되살리고, 서비스를 내린 뒤면 되돌린다(update_on_exit).
    update_arm_exit
    # **내리기 전에** — 타이머를 멈추고 도는 주기 일(백업의 pg_dump 등)이 끝나기를 기다린다.
    update_pause_timers
    update_wait_jobs

    # 여기부터 준비됨을 볼 때까지 실패하면(끊겨도) 직전 SIF 로 되돌리고 다시 켠다 — **내리기 전에** 세운다.
    UPDATE_DOWN=1
    info "$SERVICE_NAME 중지"
    systemctl stop "$SERVICE_NAME" || true
    # 워커도 함께 — 옛 코드가 새 마이그레이션 위에서 작업을 집으면 안 된다. 하던 작업은
    # 끝까지 기다린다(TimeoutStopSec). 못 끝낸 것은 다른 워커가 되살린다.
    systemctl stop "$WORKER_SERVICE_NAME" 2>/dev/null || true

    # **직전 이미지를 남긴다.** 롤백은 이 파일을 되돌리는 것뿐이다. 새 SIF 는 이미 옆에 있어 옮기기만
    # 한다 — 서비스가 내려가 있는 동안 몇 GB 를 복사하지 않는다.
    swap_sif
    run_migrations
    UPDATE_MIGRATED=1
    run_notices
    # 템플릿(경로·하드닝)이 바뀌었을 수 있으므로 다시 렌더한다.
    render_service_unit

    systemctl start "$SERVICE_NAME"
    # **준비됨이 설 때까지 되돌리기를 쥔다** — 기동하다 죽거나 503 이면 직전 판으로 되돌리고 0 이 아닌
    # 값으로 끝난다. 기다리는 시간은 UPDATE_READY_SECONDS(기본 120 — 첫 기동은 CAD 엔진을 불러와 느리다).
    info "준비됨(/api/health/ready)을 기다립니다 — 최대 약 ${UPDATE_READY_SECONDS:-120}초"
    health_check "${UPDATE_READY_SECONDS:-120}" \
        || err "새 판($VERSION)이 준비되지 않았습니다 — 직전 판으로 되돌립니다. 원인: journalctl -u $SERVICE_NAME -n 80"
    # 되돌리기는 여기까지 — 덫은 끝까지 둔다(뒤의 setup_* 가 실패해도 · 끊겨도 타이머는 되살린다).
    UPDATE_DOWN=0

    setup_worker
    # MCP 도 함께 갱신(소스 교체 + 유닛 재렌더 + 재기동). 비치명적.
    setup_mcp || warn "MCP 설정 건너뜀(비치명적)"
    setup_sync_timer || warn "동기화 타이머 건너뜀(비치명적)"
    setup_metrics_timer || warn "지표 타이머 건너뜀(비치명적)"
    setup_backup_timer || warn "백업 타이머 건너뜀(비치명적)"
    setup_cleanup_timer || warn "청소 타이머 건너뜀(비치명적)"
    # 위의 setup_* 가 다시 건 것 말고도 — update 가 멈춘 타이머를 되살린다(끈 것은 그대로).
    update_resume_timers
    setup_lb
    check_doe_dir

    cat <<MSG

[OK] 갱신 완료. ($VERSION)

  **파일만 되돌아간다 — 마이그레이션은 취소되지 않는다.**
  롤백:
    sudo systemctl stop $SERVICE_NAME $WORKER_SERVICE_NAME
    sudo mv $INSTALL_DIR/app.sif.prev $INSTALL_DIR/app.sif
    sudo systemctl start $SERVICE_NAME$( [[ "$WORKER_ENABLED" == "1" ]] && echo " $WORKER_SERVICE_NAME" )
$( [[ "$WORKER_ENABLED" == "1" ]] || echo "
  작업 워커는 꺼 둔 채입니다(대기 서버). 이 서버가 일을 받게 되면: sudo ./deploy.sh worker on" )
MSG
}

cmd_reset() {
    cat <<MSG

  ⚠ 초기화 — 다음이 **전부 사라집니다**:
      DB       : $DB_NAME 을 지우고 빈 상태로 다시 만듭니다
      첨부     : $FILESTORE_HOST_DIR/* 를 지웁니다
  .env · DB 역할 · systemd 유닛은 그대로 둡니다.

MSG
    read -r -p "정말 진행하려면 '$DB_NAME' 을 그대로 입력하세요: " confirm
    [[ "$confirm" == "$DB_NAME" ]] || err "취소했습니다. 아무것도 바뀌지 않았습니다."

    pg_in_recovery && err "이 서버의 DB 는 대기입니다 — 초기화는 주 서버에서."
    systemctl stop "$SERVICE_NAME" 2>/dev/null || true
    info "데이터베이스 재생성: $DB_NAME"
    sudo -u postgres psql -v ON_ERROR_STOP=1 <<SQL
DROP DATABASE IF EXISTS "$DB_NAME";
CREATE DATABASE "$DB_NAME" OWNER "$DB_USER" ENCODING 'UTF8';
SQL
    info "첨부 삭제"
    as_op find "$FILESTORE_HOST_DIR" -mindepth 1 -delete 2>/dev/null || true

    run_migrations
    run_seed
    run_notices
    systemctl start "$SERVICE_NAME"
    health_check || true
    echo
    echo "[OK] 초기화 완료. 위에 찍힌 관리자 임시 비밀번호로 로그인하세요."
}

cmd_status() {
    echo "== $APP_NAME ($APP_SLUG) · 확장 ${EXTENSIONS:-없음} =="
    echo "  설치 경로 : $INSTALL_DIR$( [[ -n "$DATA_DIR" ]] && echo "  · 공용 $DATA_DIR" )"
    echo "  DB        : $DB_NAME @ $DB_HOST"
    echo "  포트      : $APP_PORT"
    [[ -f "$INSTALL_DIR/app.sif" ]] && echo "  SIF       : $(stat -c '%y' "$INSTALL_DIR/app.sif")"
    echo
    systemctl --no-pager --lines=10 status "$SERVICE_NAME" || true
    echo
    echo "== /api/health =="
    health_check 3 || true
    echo
    echo "== 작업 워커 ($WORKER_SERVICE_NAME) =="
    if [[ "$WORKER_ENABLED" != "1" ]]; then
        echo "  끔 — 대기(클론) 서버. 주 서버의 워커만 작업을 집는다. 전환하면: sudo ./deploy.sh worker on"
        if systemctl is-active --quiet "$WORKER_SERVICE_NAME" 2>/dev/null; then
            echo "  ⚠ 그런데 지금 돌고 있습니다 — 주 서버의 작업을 집어 파일이 갈라집니다: sudo ./deploy.sh worker off"
        fi
    elif [[ -f "$WORKER_SERVICE_UNIT" ]]; then
        systemctl --no-pager --lines=3 status "$WORKER_SERVICE_NAME" || true
    else
        echo "  없음 — 파일 가져오기가 「대기」 에 머뭅니다. sudo ./deploy.sh update"
    fi
    if [[ -f "$MCP_SERVICE_UNIT" ]]; then
        echo
        echo "== MCP ($MCP_SERVICE_NAME · http://$MCP_HOST:$MCP_PORT/mcp) =="
        systemctl --no-pager --lines=5 status "$MCP_SERVICE_NAME" || true
    fi
    echo
    echo "== 실험계획 공유 폴더 =="
    if [[ -n "$DOE_HOST_DIR" ]]; then
        echo "  $DOE_HOST_DIR → 컨테이너의 /data/doe-export"
        if as_op sh -c "touch '$DOE_HOST_DIR/.deploy-write-test' && rm -f '$DOE_HOST_DIR/.deploy-write-test'" 2>/dev/null; then
            echo "  쓰기: 된다 · 스터디 $(find "$DOE_HOST_DIR" -maxdepth 1 -mindepth 1 -type d 2>/dev/null | wc -l) 개"
        else
            echo "  쓰기: **안 된다** — 「보내기」 가 거절됩니다(만들기는 됩니다)"
        fi
    else
        echo "  안 정함 — 만들기는 되고 「보내기」 만 막힙니다 (sudo DOE_HOST_DIR=<경로> ./deploy.sh update)"
    fi
    echo
    echo "== 물성(MatNexus) =="
    # **누구로 붙었는지까지** — 붙기는 붙는데 계정이 달라 하나도 안 보이거나, 관리자 토큰이라
    # 전부 보이는 일이 있다. 앱과 같은 SIF · 같은 .env 로 묻는다.
    if [[ -f "$ENV_FILE" ]] && grep -q '^MATNEXUS_BASE_URL=.\+' "$ENV_FILE"; then
        in_container sh -c 'cd /opt/app/backend && timeout 40 /opt/app/venv/bin/python scripts/check_matnexus.py' 2>&1 \
            | sed 's/^/  /' || warn "MatNexus 확인이 실패했습니다"
    else
        echo "  설정 안 됨 — $ENV_FILE 에 MATNEXUS_BASE_URL · MATNEXUS_TOKEN 을 적고 sudo ./deploy.sh restart"
    fi
    if [[ -f "$BACKUP_TIMER_UNIT" ]]; then
        echo
        echo "== 백업 타이머 ($BACKUP_SERVICE_NAME.timer → $BACKUP_HOST_DIR) =="
        systemctl --no-pager list-timers "${BACKUP_SERVICE_NAME}.timer" || true
        [[ -f "$BACKUP_HOST_DIR/LAST_BACKUP.txt" ]] && head -n1 "$BACKUP_HOST_DIR/LAST_BACKUP.txt"
    fi
    if [[ -f "$SYNC_TIMER_UNIT" || -f "$METRICS_TIMER_UNIT" ]]; then
        echo
        echo "== 데이터 소스 동기화 · 지표 타이머 =="
        systemctl --no-pager list-timers "${SYNC_SERVICE_NAME}.timer" "${METRICS_SERVICE_NAME}.timer" || true
    fi
    if [[ -f "$CLEANUP_TIMER_UNIT" ]]; then
        echo
        echo "== 실험계획 폴더 청소 타이머 ($CLEANUP_SERVICE_NAME.timer) =="
        systemctl --no-pager list-timers "${CLEANUP_SERVICE_NAME}.timer" || true
        echo "  기한은 관리자 화면(서버 > 설정)에서 — 공유 폴더 기본 30일 · 서버 보관 폴더 180일, 0 이면 안 지움"
    fi
    echo
    ha_status
}

# ───────────────────────── setup — 물어보고 알아서 ─────────────────────────
# 운영자가 env 이름과 순서를 외우지 않게. 답한 값은 instance · ha 설정 파일에 남아 다음 배포가
# 기억한다. 주(A)는 끝에 B 로 넘길 파일(.env · 복제 비밀번호)을 handoff/ 에 모아 두고, 대기(B)는
# 그것을 A 에서 scp 로 받아 제자리에 둔다 — 사람이 파일을 손으로 옮기지 않는다.
ask() {  # $1=변수 $2=질문 $3=기본값
    local answer
    if [[ -n "$3" ]]; then read -r -p "$2 [$3]: " answer; else read -r -p "$2: " answer; fi
    printf -v "$1" '%s' "${answer:-$3}"
}
cmd_setup() {
    local plan_only=0; [[ "${1:-}" == "--plan" ]] && plan_only=1
    [[ -t 0 || $plan_only -eq 1 ]] || err "setup 은 물어보며 진행합니다 — 터미널에서 직접(원격이면 ssh -t) 실행하세요."
    echo
    echo "== $APP_NAME_DEFAULT 설치 안내 ($VERSION) — 물음에 답하면 나머지는 이 스크립트가 합니다. 비우면 [ ] 안의 값 =="
    echo
    local role
    ask role "이 서버는 주(A) 입니까, 대기(B) 입니까? (A/B, 서버 한 대뿐이면 1)" "A"
    case "${role^^}" in A) HA_ROLE=master ;; B) HA_ROLE=backup ;; 1) HA_ROLE="" ;; *) err "A, B, 1 중 하나로 답하세요." ;; esac
    ask APP_SLUG "플랫폼 이름 — 기계용, 소문자·숫자만 (예: compcore). 설치 뒤엔 못 바꿉니다" "${APP_SLUG:-}"
    [[ "$APP_SLUG" =~ ^[a-z][a-z0-9]{0,31}$ ]] || err "소문자·숫자 한 덩어리 32자 이내여야 합니다: $APP_SLUG"
    if [[ "$HA_ROLE" == backup ]]; then
        # 이름 · 포트 · 확장은 A 의 .env 에 이미 있다 — 다시 묻지 않고 받아온 것을 쓴다.
        APP_NAME="$(instance_conf_get "$APP_SLUG" APP_NAME)"; APP_NAME="${APP_NAME:-$APP_NAME_DEFAULT}"
        APP_PORT="$(instance_conf_get "$APP_SLUG" APP_PORT)"; APP_PORT="${APP_PORT:-$APP_PORT_DEFAULT}"
        EXTENSIONS="$(instance_conf_get "$APP_SLUG" EXTENSIONS)"
    else
        ask APP_NAME "화면에 보일 이름 (예: PLM 기준정보)" "$(instance_conf_get "$APP_SLUG" APP_NAME)"
        APP_NAME="${APP_NAME:-$APP_NAME_DEFAULT}"
        ask APP_PORT "앱 포트 — 같은 서버의 다른 플랫폼과 10 이상 벌립니다" "$(instance_conf_get "$APP_SLUG" APP_PORT)"
        APP_PORT="${APP_PORT:-$APP_PORT_DEFAULT}"
        ask EXTENSIONS "켤 확장 모듈, 쉼표로 (없으면 그냥 Enter)" "$(instance_conf_get "$APP_SLUG" EXTENSIONS)"
        # **실험계획의 공유 폴더.** 해석(ANSYS)을 도는 쪽이 같은 자리를 본다 — 대개 파일 서버의
        # 마운트다. 안 정해도 DOE 는 만들어지고, 해석으로 「보내기」 만 막힌다.
        ask DOE_HOST_DIR "실험계획이 STEP 을 쏟을 공유 폴더 — 해석이 읽는 자리 (없으면 그냥 Enter)" "$(instance_conf_get "$APP_SLUG" DOE_HOST_DIR)"
    fi
    local peer_account=""
    if [[ -n "$HA_ROLE" ]]; then
        ask PEER_IP "상대 서버의 IP ($( [[ "$HA_ROLE" == master ]] && echo 'B' || echo 'A' ))" "$PEER_IP"
        [[ -n "$PEER_IP" ]] || err "상대 서버 IP 가 필요합니다."
        ask PUBLIC_HOST "사용자가 브라우저에 치는 호스트명" "${PUBLIC_HOST:-hwax.sec.samsung.net}"
        ask DATA_DIR "공용 스토리지 폴더 (예: /data/$APP_SLUG — 아직 없으면 그냥 Enter)" "$DATA_DIR"
        if [[ -z "$DATA_DIR" && "$HA_ROLE" == backup ]]; then
            ask peer_account "A 서버의 계정 이름 — .env 와 복제 비밀번호를 거기서 받아옵니다" "$OPERATOR"
            ask SSH_PORT "A 서버의 ssh 포트" "${SSH_PORT:-22}"
        fi
    fi
    # 답한 값으로 파생값을 다시 계산한다.
    INSTALL_DIR="/home/$OPERATOR/apps/$APP_SLUG"; DB_NAME="$APP_SLUG"; DB_USER="$APP_SLUG"
    SERVICE_NAME="$APP_SLUG"; SERVICE_UNIT="/etc/systemd/system/${SERVICE_NAME}.service"
    SYNC_SERVICE_NAME="${APP_SLUG}-sync"; SYNC_SERVICE_UNIT="/etc/systemd/system/${SYNC_SERVICE_NAME}.service"
    SYNC_TIMER_UNIT="/etc/systemd/system/${SYNC_SERVICE_NAME}.timer"
    METRICS_SERVICE_NAME="${APP_SLUG}-metrics"; METRICS_SERVICE_UNIT="/etc/systemd/system/${METRICS_SERVICE_NAME}.service"
    METRICS_TIMER_UNIT="/etc/systemd/system/${METRICS_SERVICE_NAME}.timer"
    MCP_SERVICE_NAME="${APP_SLUG}-mcp"; MCP_SERVICE_UNIT="/etc/systemd/system/${MCP_SERVICE_NAME}.service"
    BACKUP_SERVICE_NAME="${APP_SLUG}-backup"; BACKUP_SERVICE_UNIT="/etc/systemd/system/${BACKUP_SERVICE_NAME}.service"
    BACKUP_TIMER_UNIT="/etc/systemd/system/${BACKUP_SERVICE_NAME}.timer"
    CLEANUP_SERVICE_NAME="${APP_SLUG}-cleanup"; CLEANUP_SERVICE_UNIT="/etc/systemd/system/${CLEANUP_SERVICE_NAME}.service"
    CLEANUP_TIMER_UNIT="/etc/systemd/system/${CLEANUP_SERVICE_NAME}.timer"
    MCP_PORT=$((APP_PORT + 2)); MCP_API_BASE="http://127.0.0.1:$APP_PORT"
    [[ -n "$HA_ROLE" ]] && MCP_HOST="0.0.0.0"
    SELF_IP="${SELF_IP_GIVEN:-}"   # 상대 IP 를 이제 아니, 그쪽으로 나가는 내 주소를 다시 잰다
    ha_load
    if [[ -n "$DATA_DIR" ]]; then ENV_FILE="$DATA_DIR/.env"; FILESTORE_HOST_DIR="$DATA_DIR/filestore"; BACKUP_HOST_DIR="$DATA_DIR/backup"
    else ENV_FILE="$INSTALL_DIR/.env"; FILESTORE_HOST_DIR="$INSTALL_DIR/filestore"; BACKUP_HOST_DIR=""; fi
    LOG_HOST_DIR="$INSTALL_DIR/logs"
    if [[ -n "$DB_VIP" ]]; then DB_HOST="$DB_VIP"; elif [[ "$HA_ROLE" == backup ]]; then DB_HOST="$PEER_IP"; elif [[ "$HA_ROLE" == master ]]; then DB_HOST="$SELF_IP"; else DB_HOST="localhost"; fi

    cat <<PLAN

── 할 일 ──────────────────────────────────────────────
  플랫폼   : $( [[ "$HA_ROLE" == backup ]] && echo "($APP_SLUG) — 이름 · 포트 · 확장은 A 의 설정을 그대로 받습니다" || echo "$APP_NAME ($APP_SLUG) · 포트 $APP_PORT · 확장 ${EXTENSIONS:-없음}" )
  이 서버  : $( case "$HA_ROLE" in master) echo "주(A) $SELF_IP — 상대 B $PEER_IP";; backup) echo "대기(B) $SELF_IP — 주 A $PEER_IP";; *) echo "단독";; esac )
  DB       : 이름 $DB_NAME · 앱이 붙는 곳 $DB_HOST
  파일     : 설치 $INSTALL_DIR$( [[ -n "$DATA_DIR" ]] && echo " · 공용 $DATA_DIR" )
  순서     : 1) 패키지 · DB 역할 (prepare)$( case "$HA_ROLE" in master) echo "  2) PostgreSQL 주 (db-primary)  3) 앱 (install)  4) B 에 넘길 파일 모으기";; backup) echo "  2) A 에서 .env · 복제 비밀번호 받기  3) PostgreSQL 대기 (db-standby)  4) 앱 (install)";; *) echo "  2) 앱 (install)";; esac )
  기록     : $INSTALL_DIR/setup.log (임시 관리자 비밀번호도 여기 남습니다)
───────────────────────────────────────────────────────
PLAN
    [[ $plan_only -eq 1 ]] && return 0
    local go; read -r -p "진행할까요? (y/N): " go; [[ "${go,,}" == "y" ]] || err "취소했습니다. 아무것도 바뀌지 않았습니다."

    as_op mkdir -p "$INSTALL_DIR"
    # **A 에서 받아오는 것은 로그 기록(tee) 전에.** 비밀번호를 묻는 scp 가 tee 뒤에서 터미널을
    # 읽으면 셸이 작업을 정지시킨다(실측 — 「[2]+ Stopped」). 이미 제자리에 있으면 안 받는다.
    if [[ "$HA_ROLE" == backup && -z "$DATA_DIR" ]]; then
        if [[ -f "$ENV_FILE" && ( -f /etc/pg-ha.replpass || -f "$INSTALL_DIR/handoff/pg-ha.replpass" ) ]]; then
            info ".env 와 복제 비밀번호가 이미 있습니다 — A 에서 다시 받지 않습니다"
        else
            local handoff="$INSTALL_DIR/handoff"
            info "A($PEER_IP) 에서 .env · 복제 비밀번호 받기 — $peer_account 계정의 비밀번호를 물으면 입력하세요"
            as_op mkdir -p "$handoff"
            as_op scp -q -P "${SSH_PORT:-22}" "$peer_account@$PEER_IP:apps/$APP_SLUG/handoff/pg-ha.replpass" \
                "$peer_account@$PEER_IP:apps/$APP_SLUG/handoff/.env" "$handoff/" \
                || err "A 에서 받지 못했습니다. A 에서 setup 이 끝났는지, 계정 · IP · ssh 포트가 맞는지 확인하세요."
            install -o "$OPERATOR" -g "$OPERATOR" -m 600 "$handoff/.env" "$ENV_FILE"
            # 복제 비밀번호는 **prepare 뒤에** 제자리로(아래 backup 갈래). 그 파일은 root:postgres
            # 인데, 새 B 에는 PostgreSQL 이 아직 없어 postgres 그룹도 없다 — 여기서 넣으면
            # 「invalid group 'postgres'」 로 setup 이 멈춘다(v0.3.0 에서 실측, 2026-09-29).
        fi
    fi
    local log="$INSTALL_DIR/setup.log"
    # 화면에 찍히는 것을 전부 파일에도 — 임시 비밀번호가 「한 번만」 찍히는 문제를 여기서 푼다.
    # **파일은 tee 보다 먼저 만든다.** tee 는 뒤늦게 뜨므로 그 뒤에 chown 하면 「없는 파일」 이다(실측).
    touch "$log"; chown "$OPERATOR:$OPERATOR" "$log"; chmod 600 "$log"
    exec > >(tee -a "$log") 2>&1
    echo "[$(date -Is)] setup 시작 — $APP_NAME ($APP_SLUG) $HA_ROLE"

    cmd_prepare
    case "$HA_ROLE" in
        master)
            cmd_db primary
            cmd_install
            # B 로 넘길 것 — 운영 계정이 읽을 수 있게 모아 둔다(B 의 setup 이 scp 로 집어 간다).
            local handoff="$INSTALL_DIR/handoff"
            mkdir -p "$handoff"
            install -o "$OPERATOR" -g "$OPERATOR" -m 600 /etc/pg-ha.replpass "$handoff/pg-ha.replpass"
            install -o "$OPERATOR" -g "$OPERATOR" -m 600 "$ENV_FILE" "$handoff/.env"
            chown "$OPERATOR:$OPERATOR" "$handoff"; chmod 700 "$handoff"
            cat <<MSG

[OK] 주(A) 설치 끝. 다음은 **B 서버에서**  sudo ./deploy.sh setup  — 물음에 B 라고 답하면
     A($SELF_IP) 의 $handoff/ 에서 .env 와 복제 비밀번호를 받아 갑니다(A 계정의 비밀번호를 한 번 묻습니다).
     임시 관리자 비밀번호는 위에 찍혔고 $log 에도 있습니다.
MSG
            ;;
        backup)
            [[ -f "$ENV_FILE" ]] || err "$ENV_FILE 가 없습니다 — A 에서 setup 이 끝났나요?"
            # A 에서 받아 둔 복제 비밀번호 — 이제 PostgreSQL(과 postgres 그룹)이 있다.
            local handoff="$INSTALL_DIR/handoff"
            if [[ -f "$handoff/pg-ha.replpass" ]]; then
                install -o root -g postgres -m 640 "$handoff/pg-ha.replpass" /etc/pg-ha.replpass
                rm -rf "$handoff"
            fi
            [[ -n "$DATA_DIR" || -f /etc/pg-ha.replpass ]] \
                || err "/etc/pg-ha.replpass 가 없습니다 — A 에서 받지 못했습니다. setup 을 다시 돌리세요."
            # A 의 .env 가 정한 이름 · 포트 · 확장을 그대로 — 두 서버는 같은 인스턴스다.
            local v
            v="$(sed -n 's|^APP_NAME=||p' "$ENV_FILE" | tail -n1)";    [[ -n "$v" ]] && APP_NAME="$v"
            v="$(sed -n 's|^APP_TAGLINE=||p' "$ENV_FILE" | tail -n1)"; APP_TAGLINE="$v"
            v="$(sed -n 's|^EXTENSIONS=||p' "$ENV_FILE" | tail -n1)";  EXTENSIONS="$v"
            v="$(sed -n 's|^PORT=||p' "$ENV_FILE" | tail -n1)";        [[ -n "$v" ]] && APP_PORT="$v"
            MCP_PORT=$((APP_PORT + 2)); MCP_API_BASE="http://127.0.0.1:$APP_PORT"
            info "A 의 설정을 받았습니다 — $APP_NAME · 포트 $APP_PORT · 확장 ${EXTENSIONS:-없음}"
            cmd_db standby
            cmd_install
            cat <<MSG

[OK] 대기(B) 설치 끝. 양쪽에서  sudo ./deploy.sh status  로 확인하세요 —
     이 서버는 「역할: 대기 · streaming ← $PEER_IP」 여야 합니다.
MSG
            ;;
        *)
            cmd_install
            ;;
    esac
    echo "[$(date -Is)] setup 끝"
}

# ───────────────────────── remove — 인스턴스 지우기 ─────────────────────────
# 리허설로 올린 것을 치우거나 플랫폼을 내릴 때. **공용 폴더(DATA_DIR)는 안 지운다** — 첨부와 백업은
# 사람이 보고 지우는 것이다. 이름을 그대로 쳐야 진행된다(reset 과 같은 무늬).
cmd_remove() {
    cat <<MSG

  ⚠ 인스턴스 삭제 — $APP_NAME ($APP_SLUG). 다음이 **전부 사라집니다**:
      유닛     : $SERVICE_NAME · $WORKER_SERVICE_NAME · $MCP_SERVICE_NAME · $SYNC_SERVICE_NAME.timer · $METRICS_SERVICE_NAME.timer · $BACKUP_SERVICE_NAME.timer · $CLEANUP_SERVICE_NAME.timer
      DB       : $DB_NAME 과 역할 $DB_USER (이 서버의 PostgreSQL 이 주일 때)
      설치 폴더: $INSTALL_DIR (SIF · .env · 로그$( [[ -z "$DATA_DIR" ]] && echo ' · 첨부' ))
      기록     : $INSTANCES_DIR/$APP_SLUG.conf
  남기는 것: $( [[ -n "$DATA_DIR" ]] && echo "공용 폴더 $DATA_DIR (첨부 · 백업 · .env)" || echo "없음" ). 호스트 설정(/etc/platform-ha.conf · pg-ha)도 그대로.

MSG
    read -r -p "정말 진행하려면 '$APP_SLUG' 을 그대로 입력하세요: " confirm
    [[ "$confirm" == "$APP_SLUG" ]] || err "취소했습니다. 아무것도 바뀌지 않았습니다."

    local unit
    for unit in "$SERVICE_NAME.service" "$WORKER_SERVICE_NAME.service" "$MCP_SERVICE_NAME.service" "$SYNC_SERVICE_NAME.timer" \
                "$SYNC_SERVICE_NAME.service" "$METRICS_SERVICE_NAME.timer" "$METRICS_SERVICE_NAME.service" \
                "$BACKUP_SERVICE_NAME.timer" "$BACKUP_SERVICE_NAME.service" \
                "$CLEANUP_SERVICE_NAME.timer" "$CLEANUP_SERVICE_NAME.service"; do
        systemctl disable --now "$unit" >/dev/null 2>&1 || true
        rm -f "/etc/systemd/system/$unit"
    done
    systemctl daemon-reload
    info "유닛 삭제"
    if pg_in_recovery; then
        warn "이 서버의 DB 는 대기라 DB 는 여기서 못 지웁니다 — 주 서버에서 remove 하면 복제로 함께 사라집니다."
    else
        sudo -u postgres psql -v ON_ERROR_STOP=1 <<SQL
DROP DATABASE IF EXISTS "$DB_NAME";
DROP ROLE IF EXISTS "$DB_USER";
SQL
        info "DB · 역할 삭제: $DB_NAME"
    fi
    rm -rf "$INSTALL_DIR"
    rm -f "$INSTANCES_DIR/$APP_SLUG.conf"
    [[ -n "$LB_MODE" && "$LB_MODE" == "local" ]] && rm -f "/etc/nginx/platforms.d/$APP_SLUG.conf" "/etc/nginx/conf.d/${APP_SLUG}-upstream.conf" && { nginx -t >/dev/null 2>&1 && systemctl reload nginx || true; }
    echo
    echo "[OK] $APP_SLUG 를 지웠습니다.$( [[ -n "$DATA_DIR" ]] && echo " 공용 폴더 $DATA_DIR 는 남아 있습니다." )"
}

# 아무것도 바꾸지 않고 결과만 — ETC=<폴더> 를 주면 거기 쓰고, 없으면 임시 폴더에 쓴 뒤 화면에 보여 준다.
cmd_render() {
    local show=0
    if [[ -z "${ETC:-}" ]]; then ETC="$(mktemp -d)"; show=1; fi
    # **ETC 에서 나온 경로를 다시 잡는다.** 스크립트 맨 위(와 ha.sh)에서 빈 ETC 로
    # /etc/… 를 가리킨 채였다 — 그대로 두면 root 없이 render 하는 순간 /etc 에 쓰려다
    # 거절된다(실측). INSTANCES_DIR 은 앞서 고쳤고, **HA_CONF 도 같은 병이다**:
    # 이중화 설정을 주고 render 하면 `ha.sh: /etc/platform-ha.conf: Permission denied`
    # 로 죽는데, 그 메시지는 render 가 아무것도 안 바꾼다는 약속을 어긴 것처럼 보인다.
    INSTANCES_DIR="$ETC/etc/platform-instances"
    HA_CONF="$ETC/etc/platform-ha.conf"
    local tpl unit
    mkdir -p "$ETC/etc/systemd/system"
    # 설정 파일도 그 아래에 — 실제 배포가 남길 것과 같은 모양을 본다.
    instance_save; ha_save
    for tpl in app.service worker.service sync.service metrics.service backup.service cleanup.service; do
        [[ -f "$HERE/$tpl.template" ]] || continue
        case "$tpl" in
            app.service)     unit="$SERVICE_NAME.service" ;;
            worker.service)  unit="$WORKER_SERVICE_NAME.service" ;;
            sync.service)    unit="$SYNC_SERVICE_NAME.service" ;;
            metrics.service) unit="$METRICS_SERVICE_NAME.service" ;;
            cleanup.service) unit="$CLEANUP_SERVICE_NAME.service" ;;
            *)               unit="$BACKUP_SERVICE_NAME.service" ;;
        esac
        render_unit_paths "$HERE/$tpl.template" > "$ETC/etc/systemd/system/$unit"
    done
    render_lb
    if [[ $show -eq 1 ]]; then
        find "$ETC" -type f | sort | while read -r f; do echo "### ${f#"$ETC"}"; cat "$f"; echo; done
    else
        echo "렌더 결과: $ETC"
    fi
}

cmd_auto() {
    if [[ -f "$INSTALL_DIR/app.sif" && -f "$ENV_FILE" && -f "$SERVICE_UNIT" ]]; then
        info "기존 설치를 찾았습니다 → update"
        cmd_update
    else
        info "새 설치 → install"
        cmd_install
    fi
}

usage() {
    cat <<MSG
$APP_NAME 배포 스크립트 ($VERSION)

  sudo ./deploy.sh [setup|prepare|install|update|restart|reset|status]

  setup     **처음이면 이것.** 물음에 답하면 prepare → (DB 주/대기) → install 을 알아서
  prepare   최초 1회: apt 패키지, apptainer(공식 PPA), postgres, DB 역할·DB
  install   SIF + .env + systemd, 마이그레이션, 시드, 기동
  update    SIF 교체 + 마이그레이션 + 재시작 (자료 그대로)
  restart   앱 · 작업 워커 · MCP 를 함께 재시작 — **「.env」 를 고쳤으면 이것**
  start|stop  같은 묶음을 켜고 끈다
  units     그 묶음에 무엇이 들어 있는지만 본다 (root 없이)
  worker on|off  이 서버의 작업 워커 · 청소 타이머 — 이중화의 대기(클론) 서버는 끈다 (기억한다)
  reset     DB·첨부 초기화 (파괴적)
  remove    이 인스턴스를 지운다 — 유닛 · DB · 설치 폴더 (공용 폴더는 남김, 파괴적)
  status    서비스 상태 + health (+ 이중화 · DB 주/대기)
  (없으면)  자동: 처음이면 install, 아니면 update

  이중화(서버 두 대) — README 「이중화」:
  db-primary              이 서버의 PostgreSQL 을 주로 (복제 계정 · 감시 · 원복 잠금)
  db-standby [--from IP]  이 서버의 PostgreSQL 을 대기로 (데이터는 주에서 새로 받는다)
  db-promote              대기를 주로 (장애)      db-demote  주를 곱게 내림 (계획 전환)
  db-status               역할 · 복제 지연 · VIP
  lb                      메인 서버용 nginx 조각 · keepalived(DB VIP)를 지금 설정으로 다시 만들고 반영

지금 설정 (env 로 덮을 수 있음):
  APP_SLUG    = $APP_SLUG   (APP_NAME="$APP_NAME" EXTENSIONS=${EXTENSIONS:-없음}) — 다른 인스턴스는 APP_SLUG=<slug>
  OPERATOR    = $OPERATOR
  INSTALL_DIR = $INSTALL_DIR
  DATA_DIR    = ${DATA_DIR:-(없음 — 단독 서버, 전부 INSTALL_DIR)}
  DB_NAME     = $DB_NAME @ $DB_HOST
  DB_USER     = $DB_USER
  APP_PORT    = $APP_PORT
  MCP_ENABLED = $MCP_ENABLED   (MCP_HOST=$MCP_HOST MCP_PORT=$MCP_PORT MCP_API_BASE=$MCP_API_BASE)
  HA_ROLE     = ${HA_ROLE:-(없음)}   PEER_IP=$PEER_IP DB_VIP=${DB_VIP:-(없음)} PUBLIC_HOST=$PUBLIC_HOST LB_MODE=$LB_MODE${WEB_VIP:+ WEB_VIP=$WEB_VIP}
MSG
}

case "${1:-}" in
    setup)          shift; cmd_setup "$@" ;;
    remove)         cmd_remove ;;
    prepare)        cmd_prepare ;;
    install)        cmd_install ;;
    update)         cmd_update  ;;
    restart)        cmd_service restart ;;
    start)          cmd_service start   ;;
    stop)           cmd_service stop    ;;
    units)          cmd_units   ;;
    worker)         cmd_worker "${2:-}" ;;
    reset)          cmd_reset   ;;
    status)         cmd_status  ;;
    db-primary)     shift; ensure_dirs; cmd_db primary "$@" ;;
    db-standby)     shift; [[ "${1:-}" == "--from" ]] && shift; ensure_dirs; cmd_db standby "${1:-}" ;;
    db-promote)     cmd_db promote
                    # 승격은 DB 만 옮긴다. 이 서버가 일을 받으려면 남은 셋이 사람 손에 있다.
                    [[ "$WORKER_ENABLED" == "1" ]] || info "이 서버가 이제 주라면: .env 의 DB 주소를 이 서버로 → sudo ./deploy.sh restart → sudo ./deploy.sh worker on (상대 서버가 살아 있으면 거기서 worker off)" ;;
    db-demote)      cmd_db demote ;;
    db-status)      cmd_db status ;;
    lb)             ensure_dirs; setup_lb ;;
    render)         cmd_render ;;
    ""|auto)        cmd_auto    ;;
    -h|--help|help) usage       ;;
    *)              usage; exit 1 ;;
esac
