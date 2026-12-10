"""Optional signup contacts: Brazilian national phone, without identity matching."""
import re


def normalize_phone(value: str) -> str:
    value = value.strip()
    if not value:
        return ""
    if not re.fullmatch(r"(?:\+55|0055)?[0-9\s().-]+", value):
        raise ValueError("invalid_phone")
    digits = re.sub(r"[^0-9]", "", value)
    if value.startswith("+55"):
        digits = digits[2:]
    elif value.startswith("0055"):
        digits = digits[4:]
    elif len(digits) in (12, 13) and digits.startswith("55"):
        digits = digits[2:]
    if len(digits) not in (10, 11):
        raise ValueError("invalid_phone")
    return digits


PHONE_INPUT_JS = r"""
function signupPhoneDigits(value) {
  let digits = value.replace(/[^0-9]/g, '');
  if (/^\s*\+55/.test(value)) digits = digits.slice(2);
  else if (/^\s*0055/.test(value)) digits = digits.slice(4);
  else if ((digits.length === 12 || digits.length === 13) && digits.startsWith('55')) digits = digits.slice(2);
  return digits;
}
function formatSignupPhone(value) {
  // Preserve invalid international prefixes/overflow for an explicit error,
  // rather than silently converting them into another person's number.
  if (/^\s*\+/.test(value) && !/^\s*\+55/.test(value)) return value;
  const digits = signupPhoneDigits(value);
  if (digits.length > 11) return digits;
  if (digits.length <= 2) return digits ? '(' + digits : '';
  const local = digits.slice(2), split = digits.length > 10 ? 5 : 4;
  return '(' + digits.slice(0, 2) + ') ' + local.slice(0, split) + (local.length > split ? '-' + local.slice(split) : '');
}
const signupPhone = document.getElementById('signup-phone');
if (signupPhone) {
  const updateSignupPhone = () => {
    const original = signupPhone.value, cursor = signupPhone.selectionStart;
    const before = signupPhoneDigits(original.slice(0, cursor)).length;
    signupPhone.value = formatSignupPhone(original);
    signupPhone.setCustomValidity(!signupPhone.value || /^\([0-9]{2}\) [0-9]{4,5}-[0-9]{4}$/.test(signupPhone.value)
      ? '' : 'Informe DDD e telefone completo ou deixe o campo vazio.');
    if (cursor !== null && cursor < original.length) {
      let position = 0, seen = 0;
      while (position < signupPhone.value.length && seen < before) {
        if (/[0-9]/.test(signupPhone.value[position])) seen++;
        position++;
      }
      signupPhone.setSelectionRange(position, position);
    }
  };
  signupPhone.addEventListener('keydown', event => {
    let cursor = signupPhone.selectionStart;
    if (event.key === 'Backspace' && cursor === signupPhone.selectionEnd) {
      while (cursor > 0 && /[() -]/.test(signupPhone.value[cursor - 1])) cursor--;
      signupPhone.setSelectionRange(cursor, cursor);
    }
  });
  signupPhone.addEventListener('input', updateSignupPhone);
  signupPhone.addEventListener('change', updateSignupPhone);
  updateSignupPhone();
}
"""
