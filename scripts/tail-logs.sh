#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(dirname -- "$SCRIPT_DIR")"
cd "$PROJECT_DIR"

follow_service_logs() {
	local service="$1"
	shift
	if [[ "$service" == "broker" ]]; then
		docker compose logs "$@" "$service" | awk '
			/\[TRC\]/ {
				if (/MSG_PAYLOAD/) print
				next
			}
			{ print }
		' || true
	else
		docker compose logs "$@" "$service" || true
	fi
}

if [[ "${1:-}" == "--follow" ]]; then
	service="${2:-}"
	if [[ -z "$service" || $# -ne 2 ]]; then
		printf 'Usage: %s --follow SERVICE\n' "$0" >&2
		exit 2
	fi

	first_attempt=true
	while true; do
		if $first_attempt; then
			first_attempt=false
			follow_service_logs "$service" --follow --timestamps
		else
			printf '\nReconnecting to %s logs...\n' "$service"
			follow_service_logs "$service" --follow --timestamps --since=5s
		fi
		sleep 1
	done
fi

SESSION="compose-logs"
SCRIPT_PATH="$SCRIPT_DIR/$(basename -- "${BASH_SOURCE[0]}")"

docker compose config --quiet

tmux kill-session -t "$SESSION" 2>/dev/null || true

follow_command() {
	printf 'bash %q --follow %q' "$SCRIPT_PATH" "$1"
}

services=(collector-gnmic controller broker collector-config collector-icmp)
tmux new-session -d -s "$SESSION" "$(follow_command "${services[0]}")"
pane_ids=("$(tmux display-message -p -t "$SESSION:0.0" '#{pane_id}')")

for service in "${services[@]:1}"; do
	pane_id="$(tmux split-window -v -P -F '#{pane_id}' -t "${pane_ids[0]}" \
		"$(follow_command "$service")")"
	pane_ids+=("$pane_id")
done

tmux select-layout -t "$SESSION:0" even-vertical

tmux set -t "$SESSION" mouse on
tmux set -t "$SESSION" pane-border-status top
tmux set -t "$SESSION" pane-border-format " #{pane_title} "

for index in "${!services[@]}"; do
	tmux select-pane -t "${pane_ids[$index]}" -T "${services[$index]}"
done

tmux attach -t "$SESSION"