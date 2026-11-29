trap 'kill 0' EXIT
socat -d -d \
  PTY,raw,echo=0,link=/tmp/ttyV0 \
  PTY,raw,echo=0,link=/tmp/ttyV1 &
socat -d -d \
  PTY,raw,echo=0,link=/tmp/ttyV2 \
  PTY,raw,echo=0,link=/tmp/ttyV3 &
wait

