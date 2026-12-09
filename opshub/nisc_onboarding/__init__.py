# No Flask Blueprint here — Ops Hub's server.py is a single flat Flask app
# with plain @app.route(...) functions, not blueprints. See routes.py's
# register_nisc_routes(app), called once from server.py near app creation.
