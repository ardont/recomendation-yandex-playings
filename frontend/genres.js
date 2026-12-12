const genreLabels = new Map([
  ["adventure", "Приключения"],
  ["arcade", "Аркады"],
  ["casual", "Казуальные"],
  ["puzzles", "Головоломки"],
  ["race", "Гонки"],
  ["role", "Ролевые"],
  ["simulator", "Симуляторы"],
  ["strategy", "Стратегии"],
]);

export const genreLabel = (genre) => genreLabels.get(genre) ?? genre;
