class DuplicateTransaction(SystemExit):
    def __init__(self, candidates):
        self.candidates = candidates
        super().__init__(2)
