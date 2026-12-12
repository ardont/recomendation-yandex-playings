"""Connect the existing product's mode router to the ML engine."""


class ProductModes:
    def __init__(self, engine, option_type):
        self.engine = engine
        self.option_type = option_type

    def options(self, preferred_genres, shown, selection):
        return {
            field: [self.option_type(**option) for option in options]
            for field, options in self.engine.mode_options(preferred_genres, shown, selection).items()
        }

    def rank(self, selection, profile, session, excluded_ids, limit=5):
        return self.engine.rank_mode(selection, profile, session, excluded_ids, limit)
