#!/bin/sh
# Interactive physical-device checks. Spoken content and transcripts are not recorded.
set -eu
usage() {
    printf '%s\n' 'Usage: sh tools/operator_voice_acceptance.sh https://AUTHORIZED_HOST' \
        '       sh tools/operator_voice_acceptance.sh --loopback http://127.0.0.1:PORT' >&2
    exit 2
}
case "${1:-}" in
    https://?*) test "$#" -eq 1 || usage; origin=${1%/} ;;
    --loopback)
        test "$#" -eq 2 || usage
        origin=${2%/}
        case "$origin" in http://127.0.0.1:*|http://localhost:*) port=${origin##*:} ;; *) usage ;; esac
        case "$port" in ''|*[!0-9]*) usage ;; esac
        test "${#port}" -le 5 && test "$port" -ge 1 && test "$port" -le 65535 || usage
        printf '%s\n' 'Loopback checks cover the device and local app.'
        ;;
    *) usage ;;
esac
printf '%s\n' "Open $origin in a supported browser and sign in with a disposable test account."
printf '%s\n' 'Use consented speech. Keep recordings and transcripts out of shared logs.'
printf '%s\n' 'Speak a short, intelligible request in each language. Include a quantity, budget, diet and allergen exclusion.'
printf '%s\n' 'Compare the original editable transcript with the speech before correcting it. Keep the chosen Whisper model, language setting and any failure status in private notes.'
printf '%s\n' 'The app allows four Groq transcriptions per account per minute. Pace recordings and honor any displayed rate-limit delay.'
check() {
    printf '\n%s\n' "$1"
    printf '%s' 'Did this pass? [y/N] '
    IFS= read -r answer || answer=
    case "$answer" in y|Y|yes|YES) ;; *) printf '%s\n' 'Not passed. Check the device or application and rerun.'; exit 1 ;; esac
}
check 'Select Groq transcription and automatic language. Record English. Verify the raw transcript preserves the critical details, edit it as needed, send it and verify the resulting chat response.'
check 'Record Hindi using automatic mode and then Hindi mode. Verify that each raw transcript preserves the critical details. Review and send the preferred transcript, then verify the chat response.'
check 'Record Hinglish using automatic mode and then Hindi mode. Verify that each raw transcript preserves the critical details. Review and send the preferred transcript, then verify the chat response.'
check 'Start a recording and cancel it. Start another and cancel while transcription is processing. Verify neither recording adds text to the composer or sends a chat message.'
check 'Play an assistant response aloud and interrupt playback. Confirm the audio stops.'
printf '\n%s\n' 'If browser speech is available, switch to it, record a short request and edit the transcript.'
printf '%s' 'Did optional browser speech pass? [y/N/unsupported] '
IFS= read -r browser_answer || browser_answer=
case "$browser_answer" in
    y|Y|yes|YES) browser_status='passed' ;;
    unsupported) browser_status='unsupported' ;;
    *) browser_status='unverified or failed' ;;
esac
printf '\n%s\n' "Groq microphone and playback checks passed as reported by the operator. Optional browser speech: $browser_status. Keep the detailed evidence private."
test "$browser_status" != 'unverified or failed'
