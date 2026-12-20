const language = document.querySelector('#lang');
const copy = document.querySelector('#copy');
const endpoint = document.querySelector('#endpoint');
const labels = [...document.querySelectorAll('[data-nl]')];
labels.forEach(item => item.dataset.en = item.textContent);
let timer;
function translate(lang) {
  clearTimeout(timer);
  document.documentElement.lang = lang;
  labels.forEach(item => item.textContent = item.dataset[lang]);
  language.textContent = lang === 'en' ? 'NL' : 'EN';
  language.setAttribute('aria-label', lang === 'en' ? 'Nederlands' : 'English');
}
language.onclick = () => translate(language.textContent.toLowerCase());
if (navigator.language.startsWith('nl')) translate('nl');
endpoint.onclick = () => endpoint.select();
copy.onclick = async () => {
  clearTimeout(timer);
  const lang = document.documentElement.lang;
  try {
    await navigator.clipboard.writeText(endpoint.value);
    copy.textContent = lang === 'nl' ? 'Gekopieerd' : 'Copied!';
  } catch {
    endpoint.focus();
    endpoint.select();
    copy.textContent = lang === 'nl' ? 'Selectie' : 'Selected';
  }
  timer = setTimeout(() => copy.textContent = copy.dataset[lang], 2200);
};
