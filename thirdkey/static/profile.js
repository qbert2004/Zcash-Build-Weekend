// The unsubmitted description never leaves this page. Only fixed checkbox values enter the form.
const signals = {
  "Software and IT": /\b(it|saas|software|tech|web|digital)\b|айти|(?:^|[^а-я])ит(?:[^а-я]|$)|разработ|программ/,
  "Commerce": /retail|commerce|shop|store|магазин|торгов|продаж/,
  "Professional services": /agency|consult|services|агентств|услуг|консалт/,
  "Nonprofit": /charity|non.?profit|фонд|нко|благотвор/,
  "Manufacturing": /manufactur|factory|производ|завод/,
  "Weekday office hours": /weekday|business hours|office hours|monday to friday|будн|рабочие дни|пятиднев/,
  "Weekend work": /weekend|выходн|суббот|воскресен/,
  "Around the clock": /24\s*[\/xх]\s*7|around the clock|круглосуточ/,
  "Urgent expenses": /urgent|emergenc|срочн|экстренн|аварийн/,
  "Subscriptions": /subscri|подпис/,
  "Contractors": /contractor|freelanc|подряд|фриланс/,
  "New suppliers": /new (vendor|supplier|contractor)|нов\w*[а-я]* (поставщик|подрядчик|контрагент)/,
  "Recurring invoices": /recurr|monthly|регулярн|ежемесяч/,
  "Payroll": /payroll|salar|зарплат|оплат[аы] труда/,
  "Infrastructure": /cloud|server|hostin|infrastructure|сервер|облач|хостинг|инфраструктур/,
  "Fewer approvals": /fewer|less manual|minimal|меньше|миним|автомат/,
  "Strict oversight": /strict|oversight|control|строг|контрол|безопасн/,
  "Document every expense": /document|receipt|документ|отчёт|отчет|чек[иов]/,
  "Limit new supplier risk": /supplier risk|vendor risk|риск.{0,25}(поставщ|подряд|контраг)/,
};
document.getElementById("detect-profile").addEventListener("click", () => {
  const text = document.getElementById("business").value.toLowerCase();
  const form = document.getElementById("profile-form");
  let count = 0;
  for (const box of form.querySelectorAll("[name=tags]")) {
    box.checked = signals[box.value]?.test(text) ?? false;
    if (box.checked) count++;
  }
  form.elements.language.value = /[а-яё]/.test(text) ? "Russian" : "English";
  document.getElementById("profile-status").textContent = count
    ? count + " selected. Check the choices, especially exceptions and negatives."
    : "No matches. Select the categories below.";
});
for (const link of document.querySelectorAll('a[href="#manual"]')) {
  link.addEventListener("click", () => { document.querySelector("#manual details").open = true; });
}
