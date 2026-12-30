(() => {
  const avatar = document.getElementById('avatar');
  const status = document.getElementById('voice-status');
  const eyes = avatar.querySelector('.eyes');
  const reduced = matchMedia('(prefers-reduced-motion: reduce)');
  function blink() {
    if (!reduced.matches && !document.hidden) {
      eyes.animate([{transform:'scaleY(1)'}, {transform:'scaleY(.08)'}, {transform:'scaleY(1)'}], 165);
    }
    setTimeout(blink, 2700 + Math.random() * 3800);
  }
  setTimeout(blink, 2400);
  window.examAvatar = (state, message) => {
    avatar.dataset.state = state;
    status.textContent = message;
  };
})();
