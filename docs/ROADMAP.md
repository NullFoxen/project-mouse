# Roadmap and known issues

## Done
- [x] Bridge connection, wake, video + mic over RTSP
- [x] Voice replies with a custom personality and voice
- [x] "Hey Mouse" single-turn voice conversation
- [x] Continuous roaming with narration
- [x] Edge-based stuck detection and obstacle streaks
- [x] Goal seeking ("find the cello case") and find-open-space
- [x] Return to dock (built-in routine), including from a wedged spot
- [x] Native 2304×1296 video; book spines readable
- [x] Live debug web page
- [x] Works on any Wi-Fi network (tested on public Wi-Fi)

## Next
- [ ] **Reading feature:** "hold up a page" → read and explain it (rotate/crop, higher-res crops)
- [ ] **Whiteboard reading** from across a room
- [ ] Classroom mode: answer student questions, flipped-classroom help
- [ ] "Need help" mode: when stuck or confused, Mouse asks for a human/AI operator to take over
- [ ] Calibrate turn angles on different floors; investigate heading drift
- [ ] Better look-alike handling in goal seeking (cello case vs. guitar case)

## Known issues

From the 2026-12-19 code review, still open: bridge talk-after-rejoin is silent, reconnect storm
after a failed token refresh, audio/video pipe race on encoder restart, in-container FFmpeg
listeners outliving the STT scripts, `mouse-conversation-live.py` crashing on a single error,
hands-free stage bugs, and the debug page missing a new run's first events.

| Issue | Workaround |
|---|---|
| Occasional RTSP 404 after the robot sleeps | Run `mouse-wake` again |
| First cloud login often gets HTTP 429 | Bridge retries automatically (~15–60 s) |
| Short pivots (< 1.5 s) do almost nothing on carpet | Use ≥ 1.5 s pivots |
| He can get trapped in loops of cable or under chairs | Clear cords; `ebo/dock` often frees him |
| Vision sometimes invents book titles at low resolution or when text is sideways | Use native resolution and rotate the crop |
| Native resolution costs CPU and drops some frames | Decisions use a 1280-px copy |
