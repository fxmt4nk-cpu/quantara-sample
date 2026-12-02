\set ON_ERROR_STOP on
\getenv app_password QUANTARA_APP_PASSWORD
\getenv migrator_password QUANTARA_MIGRATOR_PASSWORD

CREATE ROLE quantara_owner NOLOGIN CREATEROLE;
CREATE ROLE quantara_migrator LOGIN CREATEROLE PASSWORD :'migrator_password';
GRANT quantara_owner TO quantara_migrator;
CREATE ROLE quantara_app LOGIN PASSWORD :'app_password';

CREATE DATABASE quantara_dev OWNER quantara_owner;
CREATE DATABASE quantara_test OWNER quantara_owner;

\connect quantara_dev
GRANT CONNECT ON DATABASE quantara_dev TO quantara_app, quantara_migrator;
GRANT CREATE ON SCHEMA public TO quantara_owner;
ALTER DEFAULT PRIVILEGES FOR ROLE quantara_owner
    GRANT SELECT, INSERT, UPDATE ON TABLES TO quantara_app;
ALTER DEFAULT PRIVILEGES FOR ROLE quantara_owner
    GRANT USAGE, SELECT ON SEQUENCES TO quantara_app;

\connect quantara_test
GRANT CONNECT ON DATABASE quantara_test TO quantara_app, quantara_migrator;
GRANT CREATE ON SCHEMA public TO quantara_owner;
ALTER DEFAULT PRIVILEGES FOR ROLE quantara_owner
    GRANT SELECT, INSERT, UPDATE ON TABLES TO quantara_app;
ALTER DEFAULT PRIVILEGES FOR ROLE quantara_owner
    GRANT USAGE, SELECT ON SEQUENCES TO quantara_app;