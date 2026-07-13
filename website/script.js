// HireLens website — تفاعلات بسيطة بلا أي backend
function toggleNav() {
  document.getElementById('navLinks').classList.toggle('open');
}

// نموذج التواصل: يبني رسالة mailto (لا يوجد سيرفر في هذه المرحلة)
function submitContact(event) {
  event.preventDefault();
  const f = event.target;
  const get = (name) => (f.elements[name] ? f.elements[name].value.trim() : '');
  const subject = encodeURIComponent('طلب ديمو HireLens — ' + (get('company') || get('name')));
  const body = encodeURIComponent(
    'الاسم: ' + get('name') + '\n' +
    'الشركة: ' + get('company') + '\n' +
    'الجوال: ' + get('phone') + '\n' +
    'الإيميل: ' + get('email') + '\n' +
    'عدد السير شهريًا: ' + get('volume') + '\n\n' +
    'الرسالة:\n' + get('message')
  );
  window.location.href = 'mailto:contact@hirelens.sa?subject=' + subject + '&body=' + body;
  const note = document.getElementById('sentNote');
  if (note) note.style.display = 'block';
  return false;
}
