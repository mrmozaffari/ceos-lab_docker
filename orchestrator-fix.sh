#!/bin/bash
# orchestrator-fix.sh - repair a freshly booted Orchestrator VM (HPE Aruba / Silver Peak) in the lab.
#
# Run it INSIDE the Orchestrator VM (ssh admin@<mgmt ip>, or the VNC screen), not on the Docker host:
#   scp orchestrator-fix.sh admin@<orchestrator ip>:/tmp/
#   ssh admin@<orchestrator ip> 'sudo bash /tmp/orchestrator-fix.sh'
#
# What it fixes (each step is skipped when it is not needed, so it is safe to run again):
#   1. nginx (the 80/443 front end of Orchestrator 9.5 and newer) cannot be started by systemd:
#      the unit waits for /run/nginx.pid but nginx.conf writes its PID elsewhere, so systemd kills it
#      after 90 s. A drop-in sets PIDFile= to the path from nginx.conf.
#   2. nginx fails at the first boot because server.crt does not exist yet (the Orchestrator creates it
#      while it starts) and nothing retries. The script waits for the certificate, then starts nginx.
#   3. The Orchestrator waits for its own front end on 443 while it starts. If it came up while nginx
#      was down, it stays in "activating (start)" with HTTP 504 from nginx. The script restarts gms once
#      after nginx is up and waits for the ping to answer.
#   4. Older Orchestrators (9.4.x) have no nginx and bind 80/443 from Java. If Java may not bind
#      those ports, the script grants cap_net_bind_service and sets ip_unprivileged_port_start=0.
#
# Options:
#   --check        only report what is wrong, change nothing
#   --no-restart   never restart gms (only fix nginx)
#   --wait MIN     minutes to wait for the Orchestrator to answer at the end (default 30, 0 = do not wait)
#   -h, --help     this text

set -u

CHECK=0
RESTART=1
WAIT_MIN=30
CERT_WAIT=300          # seconds to wait for server.crt
PING_URL="https://127.0.0.1/gms/rest/gmsserver/ping"
DROPIN_DIR=/etc/systemd/system/nginx.service.d
DROPIN="$DROPIN_DIR/pid.conf"
JAVA=/home/gms/gms/java/bin/java
NGINX_CONF=${NGINX_CONF:-/etc/nginx/nginx.conf}

usage() { sed -n '2,/^$/p' "$0" | sed 's/^# \{0,1\}//'; exit "${1:-0}"; }

while [ $# -gt 0 ]; do
    case "$1" in
        --check) CHECK=1 ;;
        --no-restart) RESTART=0 ;;
        --wait) shift; WAIT_MIN="${1:-}"
                case "$WAIT_MIN" in ''|*[!0-9]*) echo "--wait needs a number of minutes"; exit 2 ;; esac ;;
        -h|--help) usage 0 ;;
        *) echo "Unknown option: $1"; usage 2 ;;
    esac
    shift
done

if [ "$(id -u)" -ne 0 ]; then
    exec sudo bash "$0" "$@"
fi

say()  { printf '%s\n' "$*"; }
step() { printf '\n== %s\n' "$*"; }
act()  { # act "description" command...  (skipped with --check)
    local d="$1"; shift
    if [ "$CHECK" -eq 1 ]; then say "   would: $d"; return 0; fi
    say "   $d"
    "$@"
}

ping_code() { curl -sk -m 8 -o /dev/null -w '%{http_code}' "$PING_URL" 2>/dev/null || true; }
unit_exists() { systemctl cat "$1" >/dev/null 2>&1; }
listening() { ss -ltn 2>/dev/null | awk '{print $4}' | grep -qE "[:.]$1\$"; }

if ! unit_exists gms; then
    say "gms.service not found. Run this inside the Orchestrator VM, not on the Docker host."
    exit 1
fi

say "gms.service: $(systemctl is-active gms 2>/dev/null)   nginx: $(systemctl is-active nginx 2>/dev/null)   ping: $(ping_code)"
CHANGED_NGINX=0

# ------------------------------------------------------------------ nginx
if unit_exists nginx; then
    step "nginx front end"

    CONF_PID=$(grep -hE '^[[:space:]]*pid[[:space:]]' "$NGINX_CONF" 2>/dev/null | head -1 \
               | sed -E 's/^[[:space:]]*pid[[:space:]]+([^;[:space:]]+).*/\1/')
    CONF_PID=${CONF_PID:-/run/nginx.pid}
    UNIT_PID=$(systemctl show -p PIDFile --value nginx 2>/dev/null)
    UNIT_PID=${UNIT_PID:-/run/nginx.pid}
    say "   nginx.conf pid file: $CONF_PID"
    say "   systemd PIDFile:     $UNIT_PID"

    if [ "$CONF_PID" != "$UNIT_PID" ]; then
        say "   PID file mismatch: systemd would kill nginx after its start timeout"
        fix_dropin() {
            mkdir -p "$DROPIN_DIR"
            printf '[Service]\nPIDFile=%s\n' "$CONF_PID" > "$DROPIN"
            systemctl daemon-reload
        }
        act "writing $DROPIN (PIDFile=$CONF_PID)" fix_dropin
        CHANGED_NGINX=1
    else
        say "   PID file settings match"
    fi

    # certificate named in the nginx configuration (default location when not found)
    CERT=$(grep -rhE '^[[:space:]]*ssl_certificate[[:space:]]' /etc/nginx /home/gms/sc/properties 2>/dev/null \
           | head -1 | sed -E 's/^[[:space:]]*ssl_certificate[[:space:]]+([^;[:space:]]+).*/\1/')
    CERT=${CERT:-/home/gms/gms/properties/server.crt}

    if systemctl is-active --quiet nginx && listening 443; then
        say "   nginx is active and listening on 443"
    else
        say "   nginx is not serving 443"
        if [ ! -s "$CERT" ]; then
            say "   certificate $CERT does not exist yet (the Orchestrator creates it while it starts)"
            if [ "$CHECK" -eq 0 ]; then
                waited=0
                while [ ! -s "$CERT" ] && [ "$waited" -lt "$CERT_WAIT" ]; do
                    [ $((waited % 30)) -eq 0 ] && say "   waiting for the certificate ($waited/${CERT_WAIT}s)"
                    sleep 5; waited=$((waited + 5))
                done
            fi
        fi
        if [ ! -s "$CERT" ]; then
            say "   still no certificate: nginx cannot start. Is gms running? (journalctl -u gms, server.log)"
        else
            start_nginx() {
                # a hand-started nginx would hold the ports
                if ! systemctl is-active --quiet nginx && pgrep -x nginx >/dev/null 2>&1; then
                    nginx -s stop 2>/dev/null || true
                    sleep 2
                fi
                systemctl reset-failed nginx 2>/dev/null || true
                systemctl restart nginx
            }
            act "starting nginx" start_nginx
            if [ "$CHECK" -eq 0 ]; then
                if systemctl is-active --quiet nginx && listening 443; then
                    say "   nginx is up on 80/443"
                    CHANGED_NGINX=1
                else
                    say "   nginx did not start. Check: sudo nginx -t ; sudo tail /home/gms/gms/logs/nginx_error.log"
                fi
            fi
        fi
    fi
else
    # ------------------------------------------------------------- legacy (no nginx): Java binds the ports
    step "no nginx unit: older Orchestrator, Java binds 80/443 itself"
    if [ -x "$JAVA" ]; then
        REAL=$(readlink -f "$JAVA")
        CAPS=$(getcap "$REAL" 2>/dev/null)
        LOW=$(sysctl -n net.ipv4.ip_unprivileged_port_start 2>/dev/null || echo 1024)
        if [ -n "$CAPS" ] || [ "$LOW" -le 80 ]; then
            say "   Java can bind low ports already (caps: ${CAPS:-none}, ip_unprivileged_port_start=$LOW)"
        else
            say "   Java has no right to bind 80/443"
            setcap_fix() {
                setcap cap_net_bind_service=+ep "$REAL"
                sysctl -w net.ipv4.ip_unprivileged_port_start=0 >/dev/null
                printf 'net.ipv4.ip_unprivileged_port_start=0\n' > /etc/sysctl.d/99-lowports.conf
            }
            act "granting cap_net_bind_service to $REAL and lowering ip_unprivileged_port_start" setcap_fix
            CHANGED_NGINX=1
        fi
    else
        say "   $JAVA not found, skipping"
    fi
fi

# ------------------------------------------------------------------ gms
step "Orchestrator service (gms)"
CODE=$(ping_code)
say "   ping: ${CODE:-none}   gms: $(systemctl is-active gms 2>/dev/null)"

if [ "$CODE" = "200" ]; then
    say "   the Orchestrator answers, nothing to restart"
elif [ "$CHECK" -eq 1 ]; then
    say "   would: wait 30 s, restart gms once if it still does not answer"
elif [ "$RESTART" -eq 0 ]; then
    say "   --no-restart given, leaving gms alone"
elif [ "$CHANGED_NGINX" -eq 1 ] || { [ -n "$CODE" ] && [ "$CODE" != "000" ]; }; then
    # nginx was fixed in this run (or answers with 5xx): the app probably came up while the front end
    # was missing. Give it a moment first, then restart once.
    say "   giving it 30 s to answer through the fixed front end"
    for _ in 1 2 3 4 5 6; do
        sleep 5
        [ "$(ping_code)" = "200" ] && break
    done
    if [ "$(ping_code)" = "200" ]; then
        say "   it answers now"
    else
        say "   no answer: restarting gms once (non-blocking)"
        pkill -9 -f VPAdmin 2>/dev/null || true
        systemctl --no-block restart gms
    fi
else
    say "   nothing was changed and the app is not answering: it may still be starting, not restarting it"
fi

# ------------------------------------------------------------------ wait
if [ "$CHECK" -eq 0 ] && [ "$WAIT_MIN" -gt 0 ] && [ "$(ping_code)" != "200" ]; then
    step "waiting up to $WAIT_MIN min for the Orchestrator (a first start can take 15 minutes or more)"
    end=$(( $(date +%s) + WAIT_MIN * 60 ))
    while [ "$(date +%s)" -lt "$end" ]; do
        code=$(ping_code)
        if [ "$code" = "200" ]; then break; fi
        say "   $(date +%H:%M:%S)  gms: $(systemctl is-active gms 2>/dev/null)  nginx: $(systemctl is-active nginx 2>/dev/null)  ping: ${code:-none}"
        sleep 20
    done
fi

step "result"
CODE=$(ping_code)
IP=$(ip -4 -o addr show scope global 2>/dev/null | awk '{print $4}' | cut -d/ -f1 | head -1)
if [ "$CODE" = "200" ]; then
    say "   Orchestrator is up. Open https://${IP:-<mgmt0 ip>} (use a private window; the browser may hold an old UI)"
    exit 0
fi
say "   ping: ${CODE:-none}. Not answering yet."
say "   Useful: systemctl status gms nginx --no-pager | head -30"
say "           tail -n 40 /home/gms/gms/logs/nginx_error.log"
say "           grep -E '^20' /home/gms/gms/logs/server.log | grep -v VPAdmin | cut -c1-200 | tail -20"
exit 1
