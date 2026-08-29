"""Renewable-Energy Home Finder — silver-layer analytics over the raw zone.

Reads the content-addressed bronze zone (listing HTML + images) and produces a
grounded classification of which listings use renewable energy, and of what
KIND (PV generation vs solar-thermal water heating vs geothermal vs generic
eco-claim). Every asserted class must cite text and/or image evidence.

See DESIGN_renewable_finder.md for the full design ledger.
"""
