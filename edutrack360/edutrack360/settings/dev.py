# edutrack360/settings/dev.py

from .base import *

DEBUG = True

SECRET_KEY = 'django-insecure-dev-key-123'

ALLOWED_HOSTS = [
    "127.0.0.1",
    "localhost",
    "testserver",
    "192.168.xxx.xxx",  # your local IP
    ".ngrok-free.app",
]

CSRF_TRUSTED_ORIGINS = [
    "https://*.ngrok-free.app",
]


DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.postgresql',
        'NAME': 'edutrack360',
        'USER': 'edutrack_admin',
        'PASSWORD': 'selinam7', 
        'HOST': 'localhost',
        'PORT': '5432',
    }
}


STATIC_URL = '/static/'
STATICFILES_DIRS = [BASE_DIR / 'static']
MEDIA_URL = '/media/'
MEDIA_ROOT = BASE_DIR / 'media'


# Local development email backend
EMAIL_BACKEND = 'django.core.mail.backends.console.EmailBackend'
DEFAULT_FROM_EMAIL = 'Edutrack360 <noreply@edutrack360.local>'
