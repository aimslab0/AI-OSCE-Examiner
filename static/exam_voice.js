(() => {
  'use strict';
  const byId = id => document.getElementById(id);
  const room = byId('voice-room');
  const config = room.dataset;
  const state = JSON.parse(byId('voice-state').textContent);
  const live = config.live === 'true';
  const lang = config.language === 'ur' ? 'ur-PK' : 'en-US';
  const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
  const synth = window.speechSynthesis;
  const audio = new Audio();
  const avatar = window.examAvatar;
  const mic = byId('speak'), replay = byId('replay');
  const errorBox = byId('voice-error');
  const csrf = room.querySelector('[name=csrfmiddlewaretoken]').value;
  const controller = new AbortController();
  const remaining = data => data.remaining_ms ?? data.remaining_seconds * 1000;
  let deadline = config.timed === 'true' ? Date.now() + remaining(state) : Infinity;
  let closed = false, capture = null, last = null, utterance = null, watchdog;
  let retryClick, startWatch;
  const tracksOff = stream => stream?.getTracks().forEach(track => track.stop());

  function error(message = '') {
    errorBox.textContent = message;
    errorBox.hidden = !message;
  }
  function controls(recording = false) {
    mic.disabled = !recording;
    replay.disabled = true;
    mic.setAttribute('aria-pressed', String(recording));
    mic.querySelector('span').textContent = recording ? 'Stop recording' : 'Speak';
  }
  function ready(message = '') {
    if (closed) return;
    controls();
    error(message);
    mic.disabled = !last;
    replay.disabled = false;
    avatar('idle', last ? 'Tap Speak to answer' : 'Ready when you are');
  }
  function stopPlayback() {
    clearTimeout(watchdog);
    clearTimeout(startWatch);
    if (retryClick) document.removeEventListener('click', retryClick);
    retryClick = null;
    audio.onplaying = audio.onended = audio.onerror = null;
    audio.pause();
    if (utterance) {
      utterance.onstart = utterance.onend = utterance.onerror = null;
      utterance = null;
    }
    synth?.cancel();
  }
  function shutdown() {
    closed = true;
    clearInterval(timer);
    controller.abort();
    controls();
    stopPlayback();
    const active = capture;
    capture = null;
    if (active) {
      active.recognition?.abort();
      if (active.recorder?.state === 'recording') active.recorder.stop();
      tracksOff(active.stream);
    }
  }
  async function request(url, body, signal = controller.signal) {
    const options = {signal, credentials:'same-origin', cache:'no-store'};
    if (body) Object.assign(options, {method:'POST', body, headers:{'X-CSRFToken':csrf}});
    const response = await fetch(url, options);
    if (response.status === 409) {
      location.reload();
      throw new Error('The exam changed. Refreshing…');
    }
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      throw new Error(data.error || 'Could not reach the exam. Refresh to resume your current question.');
    }
    return response.json();
  }
  async function expire() {
    if (closed) return;
    shutdown();
    error();
    avatar('idle', 'Time’s up — finalizing your exam…');
    while (true) {
      try {
        const result = await request(config.timeout, new FormData(), null);
        if (result.redirect_url) return location.replace(result.redirect_url);
        // remaining_seconds is rounded down by Django. Only the server can end the exam.
        await new Promise(resolve => setTimeout(resolve, 500));
      } catch {
        error('Reconnecting to save your result…');
        await new Promise(resolve => setTimeout(resolve, 3000));
      }
    }
  }
  function tick() {
    if (closed) return;
    const seconds = Math.max(0, Math.ceil((deadline - Date.now()) / 1000));
    const pad = n => String(n).padStart(2, '0');
    byId('clock').textContent = isFinite(seconds) ? pad(Math.floor(seconds / 60)) + ':' + pad(seconds % 60) : '∞';
    byId('countdown').className = seconds < 20 ? 'urgent' : seconds < 60 ? 'low' : '';
    if (!seconds) expire();
  }
  const timer = setInterval(tick, 250);
  document.addEventListener('visibilitychange', tick);
  window.addEventListener('pagehide', shutdown);
  window.addEventListener('pageshow', e => { if (e.persisted) location.reload(); });
  tick();

  function play(prompt, userGesture = false) {
    if (closed) return;
    controls();
    stopPlayback();
    error();
    avatar('thinking', 'Preparing audio…');
    const speaking = () => {
      clearTimeout(startWatch);
      avatar('speaking', 'Examiner is speaking…');
    };
    const end = (message = '') => {
      if (closed) return;
      stopPlayback();
      ready(message);
    };
    const failed = () => end('Audio could not play. Check your device voice settings and tap Replay Last Prompt.');
    const blocked = () => {
      if (closed) return;
      if (userGesture) return failed();
      stopPlayback();
      replay.disabled = false;
      avatar('idle', 'Tap anywhere to hear the examiner');
      retryClick = () => play(prompt, true);
      document.addEventListener('click', retryClick, {once:true});
    };
    const browserVoice = () => {
      audio.onerror = null;
      if (!synth || !window.SpeechSynthesisUtterance || !prompt.ai_text) return failed();
      utterance = new SpeechSynthesisUtterance(prompt.ai_text);
      const voices = synth.getVoices();
      const voice = voices.find(v => v.lang === lang) || voices.find(v => v.lang.startsWith(config.language));
      if (voice) utterance.voice = voice;
      utterance.lang = lang;
      utterance.onstart = speaking;
      utterance.onend = () => end();
      utterance.onerror = event => event.error === 'not-allowed' ? blocked() : failed();
      // Some engines silently queue speech until the document has user activation.
      startWatch = setTimeout(blocked, 2500);
      try { synth.speak(utterance); }
      catch { blocked(); }
    };
    watchdog = setTimeout(failed, Math.max(30000, (prompt.ai_text?.length || 0) * 180));
    if (prompt.audio_base64) {
      audio.onplaying = speaking;
      audio.onended = () => end();
      audio.src = 'data:audio/mpeg;base64,' + prompt.audio_base64;
      audio.play().catch(err => {
        if (closed) return;
        if (err.name === 'NotAllowedError') blocked();
        else browserVoice();
      });
    } else browserVoice();
  }

  const record = byId('spoken-record');
  record.scrollTop = record.scrollHeight;

  function appendLine(phase, role, text) {
    record.querySelector('.empty-record')?.remove();
    const headings = record.querySelectorAll('.record-phase');
    if (headings[headings.length - 1]?.dataset.phase !== phase) {
      const heading = document.createElement('h3');
      heading.className = 'record-phase';
      heading.dataset.phase = phase;
      heading.textContent = phase;
      record.append(heading);
    }
    const line = document.createElement('article');
    line.className = 'record-line ' + role;
    const label = document.createElement('b');
    label.textContent = role === 'AI' ? 'AI Examiner' : 'Student’s spoken answer';
    const content = document.createElement('p');
    content.dir = config.language === 'ur' ? 'rtl' : 'auto';
    content.textContent = text;
    line.append(label, content);
    record.append(line);
  }

  function accept(data) {
    if (closed) return;
    if (data.completed || data.timed_out) {
      shutdown();
      location.replace(data.redirect_url);
      return;
    }
    if (deadline !== Infinity) deadline = Math.min(deadline, Date.now() + remaining(data));
    tick();
    if (closed) return;
    if (data.student_transcript) {
      // The last practical answer precedes the first viva prompt.
      appendLine(state.phase, 'STUDENT', data.student_transcript);
      appendLine(data.phase, 'AI', data.current_prompt_text);
      record.scrollTop = record.scrollHeight;
    } else if (data.turn !== state.turn) {
      location.reload();
      return;
    }
    byId('current-prompt').textContent = data.current_prompt_text || data.ai_text;
    state.phase = data.phase;
    state.turn = data.turn;
    const viva = data.phase === 'VIVA';
    byId('phase').textContent = viva ? 'Follow-up Viva' : 'Scenario / Practical';
    byId('phase').classList.toggle('viva', viva);
    byId('progress-label').textContent = data.progress_label;
    last = data;
    play(data);
  }
  async function loadPrompt() {
    controls();
    error();
    avatar('thinking', 'Loading examiner…');
    synth?.getVoices();
    try {
      accept(await request(config.greeting + (state.turn ? '?latest=1' : '')));
    } catch (err) {
      ready(err.message);
    }
  }
  replay.onclick = () => last ? play(last, true) : loadPrompt();
  if (!closed) loadPrompt();

  function listen(session) {
    const recognition = session.recognition = new Recognition();
    recognition.lang = lang;
    recognition.continuous = true;
    recognition.interimResults = true;
    recognition.onresult = e => {
      session.text = Array.from(e.results, r => r[0].transcript).join(' ').trim();
    };
    recognition.onerror = e => {
      session.problem = ['not-allowed', 'service-not-allowed'].includes(e.error)
        ? 'Allow microphone and speech recognition access in your browser, then try again.'
        : 'Speech recognition failed. Check your connection and try speaking again.';
    };
    recognition.onend = () => {
      session.ended = true;
      session.release?.();
      if (capture === session && !session.stopping && (!live || !session.recorder)) submit(session);
    };
    recognition.start();
  }

  async function startRecording() {
    if (!live && !Recognition) return ready('Mock exams require browser speech recognition. Try Chrome or Edge.');
    controls();
    error();
    avatar('idle', 'Waiting for microphone access…');
    const session = capture = {chunks:[], text:''};
    try {
      if (navigator.mediaDevices?.getUserMedia && window.MediaRecorder) {
        const stream = await navigator.mediaDevices.getUserMedia({audio:true});
        if (closed || capture !== session) return tracksOff(stream);
        session.stream = stream;
        try {
          const options = MediaRecorder.isTypeSupported('audio/webm') ? {mimeType:'audio/webm'} : {};
          const recorder = session.recorder = new MediaRecorder(stream, options);
          recorder.ondataavailable = e => { if (e.data.size) session.chunks.push(e.data); };
          session.flushed = new Promise(resolve => { recorder.onstop = resolve; });
          recorder.start();
        } catch {
          session.recorder = null;
          tracksOff(stream);
        }
      }
      if (Recognition) {
        try { listen(session); }
        catch { session.recognition = null; }
      }
      if (!session.recognition && (!live || !session.recorder)) {
        throw new Error('Voice capture is unavailable. Use HTTPS and a browser with microphone access.');
      }
      controls(true);
      avatar('listening', 'Listening to your answer…');
    } catch (err) {
      if (session.recorder?.state === 'recording') session.recorder.stop();
      tracksOff(session.stream);
      capture = null;
      ready(err.name === 'NotAllowedError'
        ? 'Microphone blocked. Allow microphone access in your browser’s site settings and tap Speak again.'
        : err.name === 'NotFoundError' ? 'No microphone found. Connect a microphone and try again.' : err.message);
    }
  }
  async function submit(session) {
    if (closed || session.stopping) return;
    session.stopping = true;
    controls();
    avatar('thinking', 'Evaluating your response…');
    const waits = [];
    if (session.recognition && !session.ended) {
      waits.push(new Promise(resolve => { session.release = resolve; }));
      session.recognition.stop();
    }
    if (session.recorder?.state === 'recording') {
      waits.push(session.flushed);
      session.recorder.stop();
    }
    tracksOff(session.stream);
    await Promise.race([Promise.all(waits), new Promise(resolve => setTimeout(resolve, 2200))]);
    if (closed) return;
    capture = null;
    if (!session.ended) session.recognition?.abort();
    if (!session.text && (!live || !session.chunks.length)) {
      return ready(session.problem || 'No speech detected. Tap Speak and try again.');
    }
    const body = new FormData();
    body.append('turn', state.turn);
    if (session.text) body.append('transcript', session.text);
    if (session.chunks.length) {
      const type = session.recorder.mimeType || session.chunks[0].type;
      const extension = type.includes('mp4') ? 'm4a' : type.includes('ogg') ? 'ogg' : type.includes('wav') ? 'wav' : 'webm';
      body.append('audio', new Blob(session.chunks, {type}), 'answer.' + extension);
    }
    try { accept(await request(config.turnUrl, body)); }
    catch (err) { ready(err.message); }
  }
  mic.onclick = () => capture ? submit(capture) : startRecording();
})();
