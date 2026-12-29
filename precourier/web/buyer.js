(() => {
  const token = location.pathname.split('/').pop(), $ = (id) => document.getElementById(id);
  const names = {en: 'English', hi: 'हिन्दी', bn: 'বাংলা', mr: 'मराठी', te: 'తెలుగు', ta: 'தமிழ்', kn: 'ಕನ್ನಡ'};
  // Written without a native reviewer, except English: see docs/INDIA-READINESS.md.
  const T = {
    en: {order: 'Your order from', ask: 'Please check your delivery details so the courier can reach you.', to: 'Delivering to', house: 'Flat or house number, building', street: 'Street and area', mark: 'Landmark', pin: 'PIN code', save: 'Send my address', ok: 'My details are correct', pay: 'Pay online', cancel: 'Cancel my order', sure: 'Cancel this order?', stop: 'Do not message me again', thanks: 'Thank you. The shop has your answer.', closed: 'This order has already been handled. Contact the shop to change it.', gone: 'This link has expired. Contact the shop about your order.', bad: 'We could not use that. Check the PIN code and address, then try again.'},
    hi: {order: 'आपका ऑर्डर:', ask: 'कृपया डिलीवरी की जानकारी जाँच लें, ताकि कूरियर आप तक पहुँच सके।', to: 'डिलीवरी यहाँ होगी', house: 'फ्लैट या मकान नंबर, बिल्डिंग', street: 'गली और इलाका', mark: 'पास की पहचान', pin: 'पिन कोड', save: 'मेरा पता भेजें', ok: 'मेरी जानकारी सही है', pay: 'ऑनलाइन भुगतान करें', cancel: 'मेरा ऑर्डर रद्द करें', sure: 'क्या यह ऑर्डर रद्द करना है?', stop: 'मुझे दोबारा संदेश न भेजें', thanks: 'धन्यवाद। दुकान को आपका जवाब मिल गया है।', closed: 'इस ऑर्डर पर काम हो चुका है। बदलाव के लिए दुकान से संपर्क करें।', gone: 'यह लिंक अब काम नहीं करता। ऑर्डर के बारे में दुकान से संपर्क करें।', bad: 'यह जानकारी सही नहीं लगी। पिन कोड और पता जाँचकर फिर कोशिश करें।'},
    bn: {order: 'আপনার অর্ডার:', ask: 'কুরিয়ার যাতে আপনার কাছে পৌঁছাতে পারে, ডেলিভারির তথ্য দেখে নিন।', to: 'ডেলিভারির জায়গা', house: 'ফ্ল্যাট বা বাড়ির নম্বর, বিল্ডিং', street: 'রাস্তা ও এলাকা', mark: 'কাছের পরিচিত জায়গা', pin: 'পিন কোড', save: 'আমার ঠিকানা পাঠান', ok: 'আমার তথ্য ঠিক আছে', pay: 'অনলাইনে টাকা দিন', cancel: 'আমার অর্ডার বাতিল করুন', sure: 'এই অর্ডার বাতিল করবেন?', stop: 'আমাকে আর বার্তা পাঠাবেন না', thanks: 'ধন্যবাদ। দোকান আপনার উত্তর পেয়েছে।', closed: 'এই অর্ডারের কাজ হয়ে গেছে। বদলাতে দোকানে যোগাযোগ করুন।', gone: 'এই লিঙ্ক আর কাজ করে না। দোকানে যোগাযোগ করুন।', bad: 'তথ্যটি নেওয়া গেল না। পিন কোড ও ঠিকানা দেখে আবার চেষ্টা করুন।'},
    mr: {order: 'तुमची ऑर्डर:', ask: 'कुरिअर तुमच्यापर्यंत पोहोचावा यासाठी डिलिव्हरीची माहिती तपासा.', to: 'डिलिव्हरीचे ठिकाण', house: 'फ्लॅट किंवा घर क्रमांक, इमारत', street: 'रस्ता आणि परिसर', mark: 'जवळची खूण', pin: 'पिन कोड', save: 'माझा पत्ता पाठवा', ok: 'माझी माहिती बरोबर आहे', pay: 'ऑनलाइन पैसे भरा', cancel: 'माझी ऑर्डर रद्द करा', sure: 'ही ऑर्डर रद्द करायची का?', stop: 'मला पुन्हा संदेश पाठवू नका', thanks: 'धन्यवाद. दुकानाला तुमचे उत्तर मिळाले.', closed: 'या ऑर्डरवर काम झाले आहे. बदलासाठी दुकानाशी संपर्क साधा.', gone: 'ही लिंक आता चालत नाही. दुकानाशी संपर्क साधा.', bad: 'ही माहिती वापरता आली नाही. पिन कोड आणि पत्ता तपासून पुन्हा प्रयत्न करा.'},
    te: {order: 'మీ ఆర్డర్:', ask: 'కొరియర్ మీ వద్దకు చేరడానికి డెలివరీ వివరాలు చూసుకోండి.', to: 'డెలివరీ చిరునామా', house: 'ఫ్లాట్ లేదా ఇంటి నంబర్, భవనం', street: 'వీధి, ప్రాంతం', mark: 'దగ్గరి గుర్తు', pin: 'పిన్ కోడ్', save: 'నా చిరునామా పంపండి', ok: 'నా వివరాలు సరైనవి', pay: 'ఆన్‌లైన్‌లో చెల్లించండి', cancel: 'నా ఆర్డర్ రద్దు చేయండి', sure: 'ఈ ఆర్డర్ రద్దు చేయాలా?', stop: 'నాకు మళ్లీ సందేశాలు పంపవద్దు', thanks: 'ధన్యవాదాలు. మీ సమాధానం దుకాణానికి అందింది.', closed: 'ఈ ఆర్డర్ పని పూర్తయింది. మార్పుల కోసం దుకాణాన్ని సంప్రదించండి.', gone: 'ఈ లింక్ గడువు ముగిసింది. దుకాణాన్ని సంప్రదించండి.', bad: 'ఈ వివరాలు తీసుకోలేకపోయాం. పిన్ కోడ్, చిరునామా చూసి మళ్లీ ప్రయత్నించండి.'},
    ta: {order: 'உங்கள் ஆர்டர்:', ask: 'கூரியர் உங்களை வந்தடைய டெலிவரி விவரங்களைச் சரிபாருங்கள்.', to: 'டெலிவரி இடம்', house: 'வீட்டு எண், கட்டிடம்', street: 'தெரு, பகுதி', mark: 'அருகிலுள்ள அடையாளம்', pin: 'பின் கோடு', save: 'என் முகவரியை அனுப்பு', ok: 'என் விவரங்கள் சரி', pay: 'ஆன்லைனில் பணம் செலுத்து', cancel: 'என் ஆர்டரை ரத்து செய்', sure: 'இந்த ஆர்டரை ரத்து செய்யவா?', stop: 'எனக்கு மீண்டும் செய்தி அனுப்ப வேண்டாம்', thanks: 'நன்றி. உங்கள் பதில் கடைக்குக் கிடைத்தது.', closed: 'இந்த ஆர்டர் ஏற்கனவே கையாளப்பட்டது. மாற்ற கடையைத் தொடர்புகொள்ளுங்கள்.', gone: 'இந்த இணைப்பு காலாவதியானது. கடையைத் தொடர்புகொள்ளுங்கள்.', bad: 'இந்த விவரத்தை ஏற்க முடியவில்லை. பின் கோடு, முகவரியைச் சரிபார்த்து மீண்டும் முயலுங்கள்.'},
    kn: {order: 'ನಿಮ್ಮ ಆರ್ಡರ್:', ask: 'ಕೊರಿಯರ್ ನಿಮ್ಮನ್ನು ತಲುಪಲು ಡೆಲಿವರಿ ವಿವರಗಳನ್ನು ಪರಿಶೀಲಿಸಿ.', to: 'ಡೆಲಿವರಿ ಸ್ಥಳ', house: 'ಫ್ಲಾಟ್ ಅಥವಾ ಮನೆ ಸಂಖ್ಯೆ, ಕಟ್ಟಡ', street: 'ರಸ್ತೆ ಮತ್ತು ಪ್ರದೇಶ', mark: 'ಹತ್ತಿರದ ಗುರುತು', pin: 'ಪಿನ್ ಕೋಡ್', save: 'ನನ್ನ ವಿಳಾಸ ಕಳುಹಿಸಿ', ok: 'ನನ್ನ ವಿವರಗಳು ಸರಿಯಾಗಿವೆ', pay: 'ಆನ್‌ಲೈನ್‌ನಲ್ಲಿ ಪಾವತಿಸಿ', cancel: 'ನನ್ನ ಆರ್ಡರ್ ರದ್ದುಮಾಡಿ', sure: 'ಈ ಆರ್ಡರ್ ರದ್ದುಮಾಡಬೇಕೆ?', stop: 'ನನಗೆ ಮತ್ತೆ ಸಂದೇಶ ಕಳುಹಿಸಬೇಡಿ', thanks: 'ಧನ್ಯವಾದಗಳು. ನಿಮ್ಮ ಉತ್ತರ ಅಂಗಡಿಗೆ ತಲುಪಿದೆ.', closed: 'ಈ ಆರ್ಡರ್ ಕೆಲಸ ಮುಗಿದಿದೆ. ಬದಲಾವಣೆಗೆ ಅಂಗಡಿಯನ್ನು ಸಂಪರ್ಕಿಸಿ.', gone: 'ಈ ಲಿಂಕ್ ಅವಧಿ ಮುಗಿದಿದೆ. ಅಂಗಡಿಯನ್ನು ಸಂಪರ್ಕಿಸಿ.', bad: 'ಈ ವಿವರ ಬಳಸಲಾಗಲಿಲ್ಲ. ಪಿನ್ ಕೋಡ್ ಮತ್ತು ವಿಳಾಸ ಪರಿಶೀಲಿಸಿ ಮತ್ತೆ ಪ್ರಯತ್ನಿಸಿ.'},
  };
  const esc = (v) => String(v ?? '').replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);
  let lang = (navigator.languages || []).map((l) => l.slice(0, 2)).find((l) => T[l]) || 'en', order = null, end = '';
  async function send(payload) {
    const response = await fetch(`/v1/buyer/${token}`, {method: 'POST', body: JSON.stringify(payload), headers: {'Content-Type': 'application/json'}});
    if (response.ok) { end = 'thanks'; draw(); return; }
    $('say').textContent = T[lang][response.status === 404 ? 'gone' : response.status === 409 ? 'closed' : 'bad'];
  }
  function draw() {
    const t = T[lang]; document.documentElement.lang = lang;
    $('langs').innerHTML = Object.entries(names).map(([k, n]) => `<button type="button" lang="${k}" data-l="${k}" aria-pressed="${k === lang}">${n}</button>`).join('');
    if (end || !order) { $('body').innerHTML = `<h1>${esc(order ? order.shop : 'PreCourier')}</h1><p role="status">${t[end || 'gone']}</p>`; return; }
    const ok = `<button type="button" class="${order.needs_address || order.pay_url ? 'plain' : ''}" data-a="confirm">${t.ok}</button>`;
    const input = (id, text, more = '') => `<label for="${id}">${text}</label><input id="${id}" name="${id}" ${more}>`;
    $('body').innerHTML = `<h1>${t.order} ${esc(order.shop)}</h1><p>${esc(order.reference)} <b>₹${esc((order.value_paise / 100).toLocaleString('en-IN'))}</b></p>
      <p>${t.ask}</p><p>${t.to}: <b>${esc(order.city)} ${esc(order.pincode)}</b></p>
      ${order.pay_url ? `<a class="button" href="${esc(order.pay_url)}">${t.pay}</a>` : ''}
      ${order.needs_address ? '' : ok}
      <form>${input('line1', t.house, 'required maxlength="200" autocomplete="address-line1"')}${input('locality', t.street, 'required maxlength="200" autocomplete="address-line2"')}${input('landmark', t.mark, 'maxlength="200"')}${input('pincode', t.pin, `inputmode="numeric" pattern="[1-9][0-9]{5}" required value="${esc(order.pincode)}"`)}
        <p id="say" class="error" role="alert"></p><button class="${order.needs_address ? '' : 'plain'}">${t.save}</button></form>
      ${order.needs_address ? ok : ''}
      <button type="button" class="plain" data-a="cancel">${t.cancel}</button><button type="button" class="plain" data-a="stop">${t.stop}</button>`;
  }
  document.addEventListener('click', (event) => {
    const {l, a} = event.target.dataset;
    if (l) { lang = l; draw(); }
    if (a === 'cancel' && !confirm(T[lang].sure)) return;
    if (a) send({answer: a});
  });
  document.addEventListener('submit', (event) => { event.preventDefault(); send({answer: 'address', ...Object.fromEntries(new FormData(event.target))}); });
  fetch(`/v1/buyer/${token}`).then(async (r) => { if (r.ok) { order = await r.json(); if (!order.open) end = 'closed'; } draw(); }).catch(draw);
})();
