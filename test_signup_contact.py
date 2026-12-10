"""The shipped phone formatter, field attributes and server normalizer agree."""
import json
import subprocess
import unittest
from html.parser import HTMLParser

import templates
from signup_contact import PHONE_INPUT_JS, normalize_phone


class SignupContactTests(unittest.TestCase):
    def test_optional_fields_are_not_required_in_html(self):
        class Inputs(HTMLParser):
            def handle_starttag(self, tag, attrs):
                if tag == "input":
                    fields.append(dict(attrs))
        fields = []
        Inputs().feed(templates.render_self_signup())
        contacts = {field["name"]: field for field in fields}
        for name in ("phone", "cnpj"):
            self.assertNotIn("required", contacts[name])
            self.assertIn("aria-describedby", contacts[name])
        self.assertIn("required", contacts["email"])
        self.assertIn("required", contacts["name"])
        self.assertEqual(contacts["phone"]["inputmode"], "numeric")

    def test_shipped_formatter_and_server_preserve_numbers_without_truncation(self):
        cases = ["", "12999991234", "1233334444", "+55 (12) 99999-1234",
                 "5512999991234", "0055 12 3333-4444", "55999991234"]
        program = "const document={getElementById:()=>null};\n" + PHONE_INPUT_JS + (
            "\nconsole.log(JSON.stringify(" + json.dumps(cases) + ".map(formatSignupPhone)));"
        )
        result = subprocess.run(["node", "-e", program], capture_output=True, text=True, check=True)
        formatted = json.loads(result.stdout)
        self.assertEqual(formatted, ["", "(12) 99999-1234", "(12) 3333-4444",
                                    "(12) 99999-1234", "(12) 99999-1234",
                                    "(12) 3333-4444", "(55) 99999-1234"])
        for raw, masked in zip(cases, formatted):
            self.assertEqual(normalize_phone(raw), normalize_phone(masked))
        for invalid in ("+1 212 555-1234", "129999912345", "+55 12 123", "call12999991234"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                normalize_phone(invalid)

    def test_input_controller_supports_typing_paste_delete_and_blank(self):
        harness = """
const listeners={};
const field={value:'',selectionStart:0,selectionEnd:0,
  addEventListener:(event,fn)=>listeners[event]=fn,
  setCustomValidity(message){this.message=message;},
  setSelectionRange(start,end){this.selectionStart=start;this.selectionEnd=end;}};
const document={getElementById:()=>field};
"""
        checks = """
const results=[];
for(const value of ['1','12','129','12999991234','+55 (12) 99999-1234','129999912345','+1 212 555-1234','']){
 field.value=value;field.selectionStart=field.selectionEnd=value.length;listeners.input();
 results.push([field.value,field.message]);
}
field.value='(12) ';field.selectionStart=field.selectionEnd=5;
listeners.keydown({key:'Backspace'});results.push(field.selectionStart);
console.log(JSON.stringify(results));
"""
        result = subprocess.run(["node", "-e", harness + PHONE_INPUT_JS + checks],
                                capture_output=True, text=True, check=True)
        rows = json.loads(result.stdout)
        self.assertEqual([row[0] for row in rows[:5]],
                         ['(1', '(12', '(12) 9', '(12) 99999-1234', '(12) 99999-1234'])
        self.assertTrue(rows[5][1])
        self.assertTrue(rows[6][1])
        self.assertEqual(rows[7], ['', ''])
        self.assertEqual(rows[8], 3)
