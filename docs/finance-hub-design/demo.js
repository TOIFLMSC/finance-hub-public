"use strict";

const portfolioExamples = [
  { id: "core", name: "Основной", account: "Брокерский счёт", mark: "◈", color: "#7154cf", tint: "#efe9fe", day: 5860, profit: 161400, income: 27400, historyStart: "2024-02-01" },
  { id: "long", name: "Долгосрочный", account: "ИИС", mark: "⌁", color: "#268a78", tint: "#e3f5ef", day: 2840, profit: 90600, income: 35800, historyStart: "2024-08-12" },
  { id: "reserve", name: "Резерв", account: "Брокерский счёт", mark: "◫", color: "#a96b1c", tint: "#fbf0de", day: 720, profit: 23100, income: 15400, historyStart: "2026-10-04", partial: true },
];

const datedValuations = {
  "2026-10-04": { core: 1410100, long: 860000, reserve: 446350 },
  "2026-10-31": { core: 1406800, long: 834500, reserve: 449450 },
  "2026-11-30": { core: 1448200, long: 906200, reserve: 466100 },
};

const positions = [
  { id: "c-equity", account: "core", name: "Орбита", ticker: "ORBT", kind: "Акции", sector: "Технологии", currency: "RUB", value: 530000, units: 500, day: 4500, price: 1060 },
  { id: "c-utility", account: "core", name: "Городские сети", ticker: "GRID", kind: "Акции", sector: "Инфраструктура", currency: "RUB", value: 405000, units: 1500, day: 1270, price: 270 },
  { id: "c-bond", account: "core", name: "Север Капитал 01", ticker: "NC01", kind: "Облигации", sector: "Финансы", currency: "RUB", value: 264000, units: 240, day: 240, price: 1100 },
  { id: "c-fund", account: "core", name: "Индексный фонд", ticker: "WIDX", kind: "Фонды", sector: "Не определён", currency: "RUB", value: 174000, units: 800, day: -150, price: 217.5 },
  { id: "c-cash", account: "core", name: "Деньги", ticker: "RUB", kind: "Деньги", sector: "Не применимо", currency: "RUB", value: 89800, units: 89800, day: 0, price: 1 },
  { id: "l-bond", account: "long", name: "Город Финанс 02", ticker: "GF02", kind: "Облигации", sector: "Финансы", currency: "RUB", value: 483000, units: 460, day: 890, price: 1050 },
  { id: "l-fund", account: "long", name: "Фонд стабильного дохода", ticker: "STBL", kind: "Фонды", sector: "Не определён", currency: "RUB", value: 319000, units: 1450, day: 1950, price: 220 },
  { id: "l-cash", account: "long", name: "Деньги", ticker: "RUB", kind: "Деньги", sector: "Не применимо", currency: "RUB", value: 112500, units: 112500, day: 0, price: 1 },
  { id: "r-bond", account: "reserve", name: "Магистраль 03", ticker: "MG03", kind: "Облигации", sector: "Инфраструктура", currency: "RUB", value: 249000, units: 240, day: 620, price: 1037.5 },
  { id: "r-fund", account: "reserve", name: "Фонд ликвидности", ticker: "LIQD", kind: "Фонды", sector: "Не определён", currency: "RUB", value: 165000, units: 1500, day: 100, price: 110 },
  { id: "r-cash", account: "reserve", name: "Деньги", ticker: "RUB", kind: "Деньги", sector: "Не применимо", currency: "RUB", value: 54450, units: 54450, day: 0, price: 1 },
];

const payouts = [
  { title: "Север Капитал 01", account: "core", kind: "Купон", status: "received", date: "2026-11-09", value: 5100 },
  { title: "Орбита", account: "core", kind: "Дивиденды", status: "received", date: "2026-11-22", value: 9200 },
  { title: "Город Финанс 02", account: "long", kind: "Купон", status: "received", date: "2026-11-18", value: 5200 },
  { title: "Магистраль 03", account: "reserve", kind: "Купон", status: "received", date: "2026-11-27", value: 4300 },
  { title: "Город Финанс 02", account: "long", kind: "Купон", status: "announced", date: "2026-12-09", value: 6100 },
  { title: "Север Капитал 01", account: "core", kind: "Купон", status: "announced", date: "2026-12-14", value: 4100 },
  { title: "Магистраль 03", account: "reserve", kind: "Амортизация", status: "announced", date: "2026-12-17", value: 12400 },
  { title: "Городские сети", account: "core", kind: "Дивиденды", status: "estimate", date: "2027-03-12", value: 10800 },
];

const investmentEvents = [
  ["reserve", "2026-11-30", "Покупка", "Фонд ликвидности", -3300, "Исполнена"],
  ["core", "2026-11-27", "Покупка", "Орбита", -10600, "Исполнена"],
  ["reserve", "2026-11-27", "Купон", "Магистраль 03", 4300, "Зачислен"],
  ["core", "2026-11-27", "Комиссия", "Орбита", -32, "Списана"],
  ["long", "2026-11-25", "Перевод", "Из Основного портфеля", 25000, "Внутренний"],
  ["core", "2026-11-25", "Перевод", "В Долгосрочный портфель", -25000, "Внутренний"],
  ["core", "2026-11-22", "Дивиденды", "Орбита", 9200, "Зачислены"],
  ["long", "2026-11-18", "Купон", "Город Финанс 02", 5200, "Зачислен"],
  ["core", "2026-11-09", "Купон", "Север Капитал 01", 5100, "Зачислен"],
  ["long", "2026-11-03", "Пополнение", "С банковского счёта", 42000, "Зачислено"],
].map(([account, date, kind, title, value, status], index) => ({ id: `i${index}`, account, date, kind, title, value, status }));

const expenseCategories = [
  ["groceries", "Продукты", "#7961d0"], ["restaurants", "Кафе и рестораны", "#a08ade"],
  ["transport", "Транспорт", "#2c9e88"], ["home", "Дом и быт", "#e0a65e"],
  ["services", "Сервисы", "#6e92c9"], ["other", "Прочее", "#9e9dae"],
];

const expenseCards = [["main", "Основная карта"], ["joint", "Совместная карта"]];

const expensePatterns = [
  ["groceries", "Лавка у дома", 4200, 5], ["groceries", "Зелёный рынок", 3100, 5],
  ["restaurants", "Пекарня 17", 1850, 6], ["restaurants", "Сливки", 4200, 3],
  ["transport", "Городской транспорт", 450, 9], ["transport", "Вечернее такси", 2350, 4],
  ["home", "Тёплый дом", 7300, 2], ["home", "Почта и дом", 900, 2],
  ["services", "Ритм Музыка", 399, 1], ["services", "Box Cloud", 599, 1],
  ["services", "PAY·ONLINE", 890, 1], ["other", "Книжная полка", 2100, 3],
  ["other", "Мастерская 08", 3350, 2],
];

const expenseEvents = ["08", "09", "10", "11"].flatMap((month, monthIndex) => {
  return expensePatterns.flatMap(([category, merchant, amount, count], pattern) => {
    return Array.from({ length: count }, (_, index) => {
      const day = category === "services" ? [9, 12, 21][pattern - 8] : 1 + (index * 7 + pattern * 3 + monthIndex * 2) % 28;
      const raw = category === "services" ? amount : Math.round(amount * (1 + ((pattern * 4 + index * 3 + monthIndex) % 9 - 4) / 20));
      return { id: `e${month}${pattern}-${index}`, date: `2026-${month}-${String(day).padStart(2, "0")}`, category, merchant,
        value: raw, account: (index * 2 + pattern) % 5 < 2 ? "joint" : "main", kind: "Покупка", status: "Операция проведена" };
    });
  });
}).concat([
  { id: "er1", date: "2026-11-24", category: "home", merchant: "Тёплый дом", value: -1260, account: "joint", kind: "Возврат", status: "Операция проведена" },
  { id: "er2", date: "2026-11-17", category: "groceries", merchant: "Зелёный рынок", value: -340, account: "joint", kind: "Возврат", status: "Операция проведена" },
  { id: "er3", date: "2026-10-20", category: "other", merchant: "Книжная полка", value: -1400, account: "main", kind: "Возврат", status: "Операция проведена" },
  { id: "er4", date: "2026-11-30", category: null, merchant: "На свой накопительный счёт", value: 20000, account: "main", kind: "Перевод", status: "Операция проведена" },
  { id: "er5", date: "2026-11-30", category: "other", merchant: "Книжная полка", value: 1800, account: "main", kind: "Покупка", status: "Отклонена" },
]);

const subscriptionExamples = [
  { id: "music", name: "Ритм Музыка", bankName: "RITM MUSIC", category: "Сервисы · музыка", amount: 399, cadence: "Ежемесячно", day: 9, status: "auto", mark: "♪", classification: "Подписка", reason: "Название и регулярность совпали. В демонстрационном примере у сервиса есть ежемесячный тариф с той же суммой.", evidence: "Тариф «Музыка · Месяц»" },
  { id: "cloud", name: "Box Cloud", bankName: "BOX·CLOUD", category: "Сервисы · хранилище", amount: 599, cadence: "Ежемесячно", day: 12, status: "manual", mark: "☁", classification: "Подписка", reason: "Владелец подтвердил сервис и тариф вручную.", evidence: "Решение владельца" },
  { id: "payment", name: "PAY·ONLINE", bankName: "PAY·ONLINE", category: "Категория не определена", amount: 890, cadence: "Около месяца", day: 21, status: "review", mark: "◇", classification: "Платёж через посредника", reason: "Посредник принимает разные виды платежей. Название конечного сервиса и условия тарифа неизвестны.", evidence: "Страница платёжного посредника" },
  { id: "design", name: "Studio Draft", bankName: "STUDIO DRAFT", category: "Сервисы · работа", amount: 3600, cadence: "Раз в год", day: 18, status: "manual", mark: "◫", classification: "Подписка", reason: "Владелец подтвердил годовой тариф и дату продления.", evidence: "Решение владельца" },
];
