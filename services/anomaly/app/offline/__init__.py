"""Offline training path (docs/decisions/0005): export a snapshot, train outside the stack, import as challenger.

export.py and import_model.py run inside the stack (they need the database and MLflow); train.py runs in Google Colab
or on a laptop from a snapshot alone and is the only module here that fits a model.
"""
