#!/bin/ash
umask 077
export LC_ALL=C
unset http_proxy https_proxy all_proxy HTTP_PROXY HTTPS_PROXY ALL_PROXY no_proxy NO_PROXY
d=$(mktemp -d /tmp/pw-long.XXXXXX) || exit 1
jobs_list=""
cleanup() {
    failed=0
    for slot in $jobs_list; do
        if [ -f "$d/$slot.pid" ]; then
            pid=$(cat "$d/$slot.pid")
            if [ -r "/proc/$pid/status" ] && [ "$(awk '/^PPid:/{print $2}' "/proc/$pid/status")" = "$$" ]; then
                kill "$pid" 2>/dev/null
                wait "$pid" 2>/dev/null
            elif kill -0 "$pid" 2>/dev/null; then
                failed=1
            fi
        fi
        rm -f "$d/$slot.json" "$d/$slot.pid" "$d/$slot.log"
    done
    rm -f "$d"/out[1-4]
    rmdir "$d" 2>/dev/null && [ "$failed" = 0 ]
}
trap cleanup 0
trap 'exit 1' HUP TERM INT
if ! command -v curl >/dev/null || ! curl -q -V | grep -iw https >/dev/null; then
    echo 'PW {"error":"curl"}'; exit 1
fi
if [ ! -r /proc/net/tcp ]; then echo 'PW {"error":"openwrt"}'; exit 1; fi
findbin() {
    p=$(uci -q get "passwall.@global_app[0].$2" 2>/dev/null)
    case "$p" in /*) if [ -f "$p" ] && [ -x "$p" ]; then echo "$p"; return; fi;; esac
    command -v "$1" && return
    for p in "/usr/share/passwall/bin/$1" "/tmp/etc/passwall/bin/$1"; do
        if [ -f "$p" ] && [ -x "$p" ]; then echo "$p"; return; fi
    done
}
xr=$(findbin xray xray_file)

vnum() {
    if [ -n "$1" ]; then "$1" version </dev/null 2>/dev/null | head -n 1 | awk '{for(i=1;i<=NF;i++) if ($i ~ /^[0-9]+[.][0-9]+/) {print $i;exit}}' | tr -cd '0-9.' | cut -c1-30; fi
}
printf 'PW {"ready":true,"xray":"%s","clock":%s}\n' "$(vnum "$xr")" "$(date +%s)"
listening() {
    hex=$(printf '%04X' "$port")
    awk -v p=":$hex" '$4=="0A" && substr($2,length($2)-4)==p {ok=1} END{exit !ok}' /proc/net/tcp
}

fetch() {
   tag=$1
   shift
   raw=$(curl -q -s --noproxy '' --proxy "socks5h://127.0.0.1:$port" -o /dev/null \
      -w '%{http_code} %{time_connect} %{time_appconnect} %{time_starttransfer} %{time_total} %{size_download}' \
      "$@" </dev/null 2>/dev/null)
   printf '"%s %s"' "$?" "$raw" >"$d/out$tag"
}
while IFS=' ' read -r -t 150 op slot port body; do
    case "$op" in
      bye) if cleanup; then trap - 0; echo 'PW {"done":true}'; else echo 'PW {"done":false}'; fi; exit 0;;
      ping) echo 'PW {"pong":true}'; continue;;
    esac
    case "$slot" in ''|*[!0-9]*) exit 1;; esac
    case "$port" in ''|*[!0-9]*) exit 1;; esac
    case "$op" in
      start)
        if listening; then echo 'PW {"result":"local_busy"}';continue;fi
        jobs_list="$jobs_list $slot"
        printf '%s\n' "$body" >"$d/$slot.json" || exit 1
        if ! "$xr" run -test -c "$d/$slot.json" >"$d/$slot.log" 2>&1 </dev/null; then
            echo 'PW {"result":"router_config"}';continue
        fi
        "$xr" run -c "$d/$slot.json" >"$d/$slot.log" 2>&1 </dev/null &
        pid=$!
        echo "$pid" >"$d/$slot.pid"
        n=0
        while [ "$n" -lt 5 ] && kill -0 "$pid" 2>/dev/null && ! listening; do
            sleep 1; n=$((n+1))
        done
        if kill -0 "$pid" 2>/dev/null && listening; then echo 'PW {"result":"ok"}'
        else echo 'PW {"result":"router_start"}'; fi;;
      test)
        pid=$(cat "$d/$slot.pid")
        if ! kill -0 "$pid" 2>/dev/null || ! listening; then echo 'PW {"result":"router_exit"}';continue;fi
        fetch 1 -I --connect-timeout 3 --max-time 5 https://www.google.com/generate_204 & a=$!
        fetch 2 --connect-timeout 7 --max-time 12 --max-filesize 524288 https://www.gstatic.com/generate_204 & b=$!
        fetch 3 --connect-timeout 7 --max-time 12 --max-filesize 524288 https://example.com/ & c=$!
        case "$body" in
            0) ;;
            1048576|2097152|4194304|8388608)
                fetch 4 --connect-timeout 8 --max-time 25 --max-filesize "$body" "https://speed.cloudflare.com/__down?bytes=$body" & e=$!;;
            *) exit 1;;
        esac
        wait "$a";wait "$b";wait "$c"
        if [ "$body" != 0 ]; then wait "$e"; fi
        if ! kill -0 "$pid" 2>/dev/null; then echo 'PW {"result":"router_exit"}';continue;fi
        printf 'PW {"result":"ok","rows":[%s,%s,%s' "$(cat "$d/out1")" "$(cat "$d/out2")" "$(cat "$d/out3")"
        if [ "$body" != 0 ]; then printf ',%s' "$(cat "$d/out4")"; fi
        printf ']}\n';;
      *) exit 1;;
    esac
done
