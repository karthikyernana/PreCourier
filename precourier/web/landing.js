(() => {
  const label = document.getElementById('label'), line = document.getElementById('line'), state = document.getElementById('state');
  const still = matchMedia('(prefers-reduced-motion: reduce)').matches;
  const steps = [
    () => { label.classList.add('held'); line.className = ''; line.textContent = 'Near temple'; state.textContent = 'On hold: no house number'; },
    () => { state.textContent = 'Asking the buyer on WhatsApp'; },
    () => { line.className = 'old'; state.textContent = 'Buyer replied with the full address'; },
    () => { line.className = 'new'; line.innerHTML = 'Flat 402, Ashirvad Residency<br>5th Cross, near Ganesha temple'; },
    () => { label.classList.remove('held'); state.textContent = 'Released: print the label'; },
  ];
  let timers = [];
  function play() {
    timers.forEach(clearTimeout); timers = [];
    if (still) { steps[0](); steps[3](); steps[4](); return; }
    steps.forEach((step, i) => timers.push(setTimeout(step, i * 1300)));
  }
  document.getElementById('replay').addEventListener('click', play);
  if (!still) setTimeout(play, 700);
})();
