"""The default infection: an infected node tells nobody."""


class NoInfection:
    def on_infected(self, node):
        """Do nothing."""
