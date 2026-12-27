#!/bin/sh
# Interactive physical-device checks. Spoken content and transcripts are not recorded.
set -eu
case "${1:-}" in https://*) origin=${1%/} ;; *) printf '%s\n' 'Usage: sh tools/operator_voice_acceptance.sh https://AUTHORIZED_HOST' >&2; exit 2 ;; esac
printf '%s\n' "Open $origin in a supported browser and sign in with a disposable test account."
printf '%s\n' 'Use consented speech. Keep recordings and transcripts out of shared logs.'
check() {
    printf '\n%s\n' "$1"
    printf '%s' 'Did this pass? [y/N] '
    IFS= read -r answer || answer=
    case "$answer" in y|Y|yes|YES) ;; *) printf '%s\n' 'Not passed. Check the device or application and rerun.'; exit 1 ;; esac
}
check 'Select Groq transcription and automatic language. Record intelligible English, review and edit the transcript, then send it through chat.'
check 'Record intelligible Hindi using automatic and Hindi modes. Compare each editable transcript with the spoken words, including any quantity or restriction.'
check 'Record intelligible Hinglish using automatic and Hindi modes. Review quantities and restrictions without silently correcting the transcript.'
check 'Start a recording, cancel it, and verify it neither submits nor changes the composer later.'
check 'Play an assistant response aloud and interrupt playback. Confirm the audio stops.'
check 'Select browser speech, record a short request, edit the transcript, and verify typing remains available.'
printf '\n%s\n' 'Physical voice checks passed as reported by the operator. Keep the detailed evidence private.'
