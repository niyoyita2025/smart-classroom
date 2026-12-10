import os
import sys
import threading

from django.apps import AppConfig


def _warm_up_models():
    """Load scikit-learn and the 3 models once, so the first device request is fast."""
    try:
        from . import anomaly, forecast, ml
        ml.load_model()
        anomaly.load_model()
        forecast.load_models()
    except Exception:   # never stop the server because of a model file
        pass


class MonitorConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'monitor'

    def ready(self):
        serving = 'runserver' in sys.argv and (os.environ.get('RUN_MAIN') == 'true' or '--noreload' in sys.argv)
        if serving or os.environ.get('WARM_UP_MODELS') == '1':      # set WARM_UP_MODELS=1 for gunicorn etc.
            threading.Thread(target=_warm_up_models, daemon=True).start()
