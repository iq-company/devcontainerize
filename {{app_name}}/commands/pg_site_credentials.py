import os
import psycopg2
from getpass import getpass

import frappe
from frappe.utils import random_string
from frappe.utils import CallbackManager

class PostgresSiteGredentials:
	def __init__(self,
				site_config,
				db_name=None,
				db_schema=None,
				db_root_username=None,
				db_root_password=None,
				db_host=None,
				db_port=None,
				db_user=None,
				db_user_password=None):

		os.environ["FRAPPE_STREAM_LOGGING"] = "1"

		self.flags = frappe._dict()
		self.defined_values = {}
		self.cleanup_manager = CallbackManager()
		self.site_config = site_config
		self.site_config['db_type'] = 'postgres'

		self.db_host = self.read_config_value(db_host, 'db_host')
		self.db_port = self.read_config_value(db_port, 'db_port')

		if not db_port and self.db_port == "3306":
			self.db_port = 5432

		self.db_name = self.read_config_value(db_name, 'db_name', lambda _x: self._generate_db_name())
		self.db_schema = self.read_config_value(db_schema, 'db_schema', 'public')
		self.db_root_username = self.read_config_value(db_root_username, 'root_login', 'postgres')
		self.db_root_password = self.read_config_value(db_root_password, 'root_password', lambda _x: getpass(f"Postgres super user ({self.db_root_username}) password: "))

		self.db_user = self.read_config_value(db_user, 'db_user', self.db_root_username)

		self.ddl_mode = (self.db_user == self.db_root_username)

		if self.db_name != self.db_user and not self.is_newest_setup() and not self.ddl_mode:
			raise Exception("db_user is not (yet) supported in this version of the setup. The db_name will be used as username.")

		self.db_user_password = self.read_config_value(db_user_password, 'db_password', lambda _x: random_string(16))

		self.db_root_db = self.db_root_username

		if self.db_name and self.db_name != self.db_root_db:
			try:
				conn = self.connect(db_name=self.db_root_db, root=True)
				self._root_connection = conn
			except psycopg2.OperationalError:
				self.db_root_db = self.db_name

			self.close_connection()
			frappe.local.flags.root_connection = None

	def is_newest_setup(self) -> bool:
		"""Check if the Frappe version supports db_user parameter in _new_site."""
		from frappe.installer import _new_site

		return 'db_user' in _new_site.__code__.co_varnames


	def setup_user_and_database_and_schema(self, rollback_callback=None, force=False, db_user_with_ddl_permission=True):
		self.rollback_callback = rollback_callback

		self.add_rollback_step(lambda: self.reconnect_root_connection.sql("end"))

		self.create_database()
		self.create_schema()
		self.create_user()
		self.set_user_permissions(db_user_with_ddl_permission=db_user_with_ddl_permission)

		self.close_connection()

	def create_user(self):
		if self.ddl_mode:
			print(f"DDL mode: Using super-user '{self.db_user}' for all operations (no separate app user)")
			try:
				self.root_connection.sql(f"ALTER USER `{self.db_user}` SET search_path TO {self.db_schema};")
				self.root_connection.commit()
			except psycopg2.errors.InsufficientPrivilege:
				self.reconnect_root_connection.sql("end")
			return

		user_already_exists = self.user_exists()

		if not self.value_explicitely_defined("db_password"):
			if user_already_exists:
				if not (user_pw := getpass(f"User password (for {self.db_user}): ")):
					raise Exception("User password is required for already existing db-user")

				self.db_user_password = user_pw

		if user_already_exists:
			print(f"User {self.db_user} already exists")
			try:
				self.root_connection.sql(f"ALTER USER `{self.db_user}` SET search_path TO {self.db_schema};")
				self.root_connection.commit()
			except psycopg2.errors.InsufficientPrivilege:
				self.reconnect_root_connection.sql("end")

			return

		self.root_connection.sql(f"CREATE USER `{self.db_user}` PASSWORD '{self.db_user_password}'")
		self.root_connection.sql(f"ALTER USER `{self.db_user}` SET search_path TO {self.db_schema};")

		self.root_connection.commit()
		self.flags.user_added = True

		self.add_rollback_step(self.drop_user)

	def create_database(self):
		self.close_connection()
		conn = self.connect(db_name=self.db_root_db, root=True)
		self._root_connection = conn

		if self.database_exists():
			print(f"Database {self.db_name} already exists")
		else:
			conn.sql("end")
			conn.sql(f"CREATE DATABASE \"{self.db_name}\" OWNER \"{self.db_root_username}\"")

			conn.commit()

			self.flags.database_added = True

			self.add_rollback_step(self.drop_database)

		frappe.db = self.reconnect_root_connection

	def create_schema(self):
		self.site_config.db_schema = self.db_schema

		if self.schema_exists():
			if self.flags.database_added:
				self.flags.schema_added = True

			print(f"Schema {self.db_schema} already exists")

			if self.check_existence(f"SELECT 1 FROM information_schema.tables WHERE table_schema = '{self.db_schema}' LIMIT 1"):
				raise Exception(f"Schema {self.db_schema} already contains tables. Abort installation.")
				return

			return

		self.root_connection.sql_ddl(f"CREATE SCHEMA `{self.db_schema}`;")
		self.root_connection.commit()

		if self.db_user != self.db_root_username:
			try:
				self.root_connection.sql_ddl(f"GRANT USAGE ON SCHEMA {self.db_schema} TO `{self.db_user}`;")
				self.root_connection.sql_ddl(f"ALTER DEFAULT PRIVILEGES IN SCHEMA {self.db_schema} GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO `{self.db_user}`;")
				self.root_connection.sql_ddl(f"ALTER DEFAULT PRIVILEGES IN SCHEMA {self.db_schema} GRANT SELECT, USAGE ON SEQUENCES TO `{self.db_user}`;")
			except psycopg2.errors.InsufficientPrivilege:
				self.reconnect_root_connection.sql("end")

		self.root_connection.commit()
		self.flags.schema_added = True

		self.add_rollback_step(self.drop_schema)

	def database_exists(self) -> bool:
		return self.check_existence(f"SELECT 1 FROM pg_database WHERE datname = '{self.db_name}'")

	def schema_exists(self) -> bool:
		return self.check_existence(f"SELECT 1 FROM pg_namespace WHERE nspname = '{self.db_schema}'")

	def user_exists(self) -> bool:
		return self.check_existence(f"SELECT 1 FROM pg_user WHERE usename = '{self.db_user}'")

	def set_user_permissions(self, db_user_with_ddl_permission=True, force=False):
		if self.flags.user_added or self.flags.schema_added or force:
			root_conn = self.reconnect_root_connection

			if self.flags.user_added and not db_user_with_ddl_permission:
				root_conn.sql(f"REVOKE ALL PRIVILEGES ON SCHEMA \"{self.db_schema}\" FROM \"{self.db_user}\"")
				root_conn.sql(f"REVOKE CREATE ON SCHEMA \"{self.db_schema}\" FROM \"{self.db_user}\"")
				root_conn.sql(f"REVOKE ALL PRIVILEGES ON DATABASE \"{self.db_name}\" FROM \"{self.db_user}\"")

			root_conn.sql(f"GRANT USAGE ON SCHEMA \"{self.db_schema}\" TO \"{self.db_user}\"")
			root_conn.sql(f"GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA \"{self.db_schema}\" TO \"{self.db_user}\"")
			root_conn.sql(f"GRANT CREATE ON SCHEMA \"{self.db_schema}\" TO \"{self.db_root_username}\"")
			root_conn.sql(f"GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA \"{self.db_schema}\" TO \"{self.db_root_username}\"")

			root_conn.sql(f"GRANT CONNECT ON DATABASE \"{self.db_name}\" TO \"{self.db_user}\"")
			root_conn.sql(f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA \"{self.db_schema}\" TO \"{self.db_user}\"")
			root_conn.sql(f"ALTER DEFAULT PRIVILEGES IN SCHEMA \"{self.db_schema}\" GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO \"{self.db_user}\";")
			root_conn.sql(f"ALTER DEFAULT PRIVILEGES IN SCHEMA \"{self.db_schema}\" GRANT USAGE, SELECT ON SEQUENCES TO \"{self.db_user}\";")
			root_conn.sql(f"ALTER DEFAULT PRIVILEGES IN SCHEMA \"{self.db_schema}\" GRANT EXECUTE ON FUNCTIONS TO \"{self.db_user}\";")
			root_conn.sql(f"ALTER DEFAULT PRIVILEGES IN SCHEMA \"{self.db_schema}\" GRANT USAGE ON TYPES TO \"{self.db_user}\";")

			try:
				self.root_connection.commit()

				root_conn.sql(f"ALTER ROLE \"{self.db_user}\" SET search_path TO {self.db_schema}")
				self.root_connection.commit()
			except psycopg2.errors.InsufficientPrivilege:
				self.reconnect_root_connection.sql("end")

	def change_owner_to_user(self):
		self.reconnect_root_connection.sql("end")

		self.root_connection.sql(f"""
							DO
							$$
							DECLARE
									obj RECORD;
									new_owner TEXT := '{self.db_user}';
									schema_name TEXT := '{self.db_schema}';
							BEGIN
									FOR obj IN
											SELECT table_name
											FROM information_schema.tables
											WHERE table_schema = schema_name
									LOOP
											EXECUTE format('ALTER TABLE %I.%I OWNER TO %I;', schema_name, obj.table_name, new_owner);
									END LOOP;

									FOR obj IN
											SELECT sequence_name
											FROM information_schema.sequences
											WHERE sequence_schema = schema_name
									LOOP
											EXECUTE format('ALTER SEQUENCE %I.%I OWNER TO %I;', schema_name, obj.sequence_name, new_owner);
									END LOOP;

									FOR obj IN
											SELECT table_name
											FROM information_schema.views
											WHERE table_schema = schema_name
									LOOP
											EXECUTE format('ALTER VIEW %I.%I OWNER TO %I;', schema_name, obj.table_name, new_owner);
									END LOOP;

									FOR obj IN
											SELECT routine_name
											FROM information_schema.routines
											WHERE routine_schema = schema_name
									LOOP
											EXECUTE format('ALTER FUNCTION %I.%I() OWNER TO %I;', schema_name, obj.routine_name, new_owner);
									END LOOP;
							END
							$$;
		""")

		self.root_connection.sql(f"""ALTER SCHEMA "{self.db_schema}" OWNER TO "{self.db_user}";""")

	def grant_usage_on_schema(self):
		if self.flags.user_added or self.flags.schema_added:
			return

		self.reconnect_root_connection.sql("end")

		try:
			self.root_connection.sql(f"GRANT USAGE ON SCHEMA \"{self.db_schema}\" TO \"{self.db_user}\"")
			self.root_connection.sql(f"GRANT ALL PRIVILEGES ON SCHEMA \"{self.db_schema}\" TO  \"{self.db_user}\";")
			self.root_connection.sql(f"GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA \"{self.db_schema}\" TO \"{self.db_user}\";")
			self.root_connection.sql(f"GRANT ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA \"{self.db_schema}\" TO \"{self.db_user}\";")
			self.root_connection.sql(f"GRANT ALL PRIVILEGES ON ALL FUNCTIONS IN SCHEMA \"{self.db_schema}\" TO \"{self.db_user}\";")

			self.root_connection.sql(f"ALTER DEFAULT PRIVILEGES IN SCHEMA \"{self.db_schema}\" GRANT ALL PRIVILEGES ON TABLES TO \"{self.db_user}\";")
			self.root_connection.sql(f"ALTER DEFAULT PRIVILEGES IN SCHEMA \"{self.db_schema}\" GRANT ALL PRIVILEGES ON SEQUENCES TO \"{self.db_user}\";")
			self.root_connection.sql(f"ALTER DEFAULT PRIVILEGES IN SCHEMA \"{self.db_schema}\" GRANT ALL PRIVILEGES ON FUNCTIONS TO \"{self.db_user}\";")

			self.root_connection.commit()
		except psycopg2.errors.InsufficientPrivilege:
			self.reconnect_root_connection.sql("end")

	def drop_database(self):
		if not self.database_exists():
			print(f"Database {self.db_name} does not exist")
			return

		conn = self.connect(db_name=self.db_root_db, root=True)
		conn.sql("end")
		self.root_connection.sql(f"DROP DATABASE IF EXISTS `{self.db_name}`")
		conn.commit()

		conn.close()

	def drop_schema(self):
		if not self.schema_exists():
			print(f"Schema {self.db_schema} does not exist")
			return

		self.root_connection.sql(f"DROP SCHEMA IF EXISTS \"{self.db_schema}\" CASCADE")

	def drop_user(self):
		if not self.user_exists():
			print(f"User {self.db_user} does not exist")
			return

		if schema_exists := self.schema_exists():
			self.root_connection.commit()
			self.root_connection.sql("end")

			self.root_connection.sql(f'REVOKE ALL PRIVILEGES ON SCHEMA "{self.db_schema}" FROM "{self.db_user}"')
			self.root_connection.sql(f'REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA "{self.db_schema}" FROM "{self.db_user}"')
			self.root_connection.sql(f'REVOKE ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA "{self.db_schema}" FROM "{self.db_user}"')
			self.root_connection.sql(f'REVOKE ALL PRIVILEGES ON ALL FUNCTIONS IN SCHEMA "{self.db_schema}" FROM "{self.db_user}"')

			self.root_connection.sql(f'ALTER DEFAULT PRIVILEGES FOR ROLE "{self.db_root_username}" IN SCHEMA "{self.db_schema}" REVOKE ALL ON TABLES FROM "{self.db_user}"')
			self.root_connection.sql(f'ALTER DEFAULT PRIVILEGES FOR ROLE "{self.db_root_username}" IN SCHEMA "{self.db_schema}" REVOKE ALL ON SEQUENCES FROM "{self.db_user}"')
			self.root_connection.sql(f'ALTER DEFAULT PRIVILEGES FOR ROLE "{self.db_root_username}" IN SCHEMA "{self.db_schema}" REVOKE ALL ON FUNCTIONS FROM "{self.db_user}"')
			self.root_connection.sql(f'ALTER DEFAULT PRIVILEGES FOR ROLE "{self.db_root_username}" IN SCHEMA "{self.db_schema}" REVOKE ALL ON TYPES FROM "{self.db_user}"')

			self.root_connection.sql(f'ALTER DEFAULT PRIVILEGES FOR ROLE "{self.db_user}" IN SCHEMA {self.db_schema} REVOKE ALL ON TABLES FROM "{self.db_root_username}"')
			self.root_connection.sql(f'ALTER DEFAULT PRIVILEGES FOR ROLE "{self.db_user}" IN SCHEMA {self.db_schema} REVOKE ALL ON SEQUENCES FROM "{self.db_root_username}"')
			self.root_connection.sql(f'ALTER DEFAULT PRIVILEGES FOR ROLE "{self.db_user}" IN SCHEMA {self.db_schema} REVOKE ALL ON FUNCTIONS FROM "{self.db_root_username}"')
			self.root_connection.sql(f'ALTER DEFAULT PRIVILEGES FOR ROLE "{self.db_user}" IN SCHEMA {self.db_schema} REVOKE ALL ON TYPES FROM "{self.db_root_username}"')

			self.root_connection.sql(f'ALTER DEFAULT PRIVILEGES FOR ROLE "{self.db_root_username}" IN SCHEMA {self.db_schema} REVOKE ALL ON TABLES FROM "{self.db_name}"')
			self.root_connection.sql(f'ALTER DEFAULT PRIVILEGES FOR ROLE "{self.db_root_username}" IN SCHEMA {self.db_schema} REVOKE ALL ON SEQUENCES FROM "{self.db_name}"')
			self.root_connection.sql(f'ALTER DEFAULT PRIVILEGES FOR ROLE "{self.db_root_username}" IN SCHEMA {self.db_schema} REVOKE ALL ON FUNCTIONS FROM "{self.db_name}"')
			self.root_connection.sql(f'ALTER DEFAULT PRIVILEGES FOR ROLE "{self.db_root_username}" IN SCHEMA {self.db_schema} REVOKE ALL ON TYPES FROM "{self.db_name}"')

		if self.database_exists():
			self.root_connection.sql(f'REVOKE ALL PRIVILEGES ON DATABASE "{self.db_name}" FROM "{self.db_user}"')

			if schema_exists:
				self.root_connection.sql(f'REVOKE ALL ON SCHEMA "{self.db_schema}" FROM "{self.db_user}"')

		self.root_connection.sql(f"REASSIGN OWNED BY `{self.db_user}` TO `{self.db_root_username}`")

		self.root_connection.commit()

		self.root_connection.sql_ddl(f"DROP OWNED BY \"{self.db_user}\"")
		self.root_connection.sql_ddl(f"DROP USER IF EXISTS \"{self.db_user}\"")
		self.root_connection.sql_ddl(f"DROP ROLE IF EXISTS \"{self.db_user}\"")
		self.root_connection.commit()

	def add_rollback_step(self, step):
		if hasattr(self, 'rollback_callback') and self.rollback_callback:
			self.rollback_callback.add(step)

	def add_cleanup_step(self, step):
		self.cleanup_manager.add(step)
		return step

	def _generate_db_name(self) -> str:
		import hashlib

		return (
			"_"
			+ hashlib.sha1(
				os.path.realpath(frappe.get_site_path()).encode(), usedforsecurity=False
			).hexdigest()[:16]
		)

	def value_explicitely_defined(self, property_name) -> bool:
		return self.defined_values.get(property_name, False)

	def read_config_value(self, val, config_dict_property_name=None, fallback_value=None):
		if not config_dict_property_name:
			config_dict_property_name = "_undefined_cfg_prop_"

		self.defined_values[config_dict_property_name] = False

		if val is None or val == "":
			if config_dict_property_name in self.site_config:
				val = self.site_config[config_dict_property_name]
				self.defined_values[config_dict_property_name] = True
		else:
			self.defined_values[config_dict_property_name] = True

		if not self.defined_values[config_dict_property_name] and fallback_value:
			val = fallback_value(val) if callable(fallback_value) else fallback_value

		return val

	def check_existence(self, query) -> bool:
		return True if self.root_connection.sql(query) else False

	def close_connection(self):
		if hasattr(self, "_root_connection"):
			self._root_connection.close()
			del self._root_connection
			frappe.local.flags.root_connection = None

	def sql_path_framework_base(self) -> str:
		return os.path.join(frappe.utils.get_bench_path(), "apps/frappe/frappe/database/postgres/framework_postgres.sql")

	def generate_schema_focused_db_sql(self) -> str:
		schema_focused_sql = self.copy_and_prepend_sql(
			source=self.sql_path_framework_base(),
			destination=f"/tmp/tmp_framework_pg_{random_string(8)}.sql",
			schema=self.db_schema)

		print("Generated schema-focused SQL file:", schema_focused_sql)

		self.add_rollback_step(self.add_cleanup_step(lambda: os.remove(schema_focused_sql)))

		return schema_focused_sql

	def copy_and_prepend_sql(self, source, destination, schema):
		with open(source, 'r') as src_file:
			sql_content = src_file.read()

		new_content = f"SET search_path TO {schema};\n\n" + sql_content

		with open(destination, 'w') as dest_file:
			dest_file.write(new_content)

		return destination

	def cleanup(self):
		self.close_connection()
		self.cleanup_manager.run()

	@property
	def root_connection(self):
		if hasattr(self, "_root_connection"):
			return self._root_connection

		self.site_config["db_host"] = self.db_host
		self.site_config["db_port"] = self.db_port

		self._root_connection = self.connect(db_name=self.db_name, root=True)
		frappe.local.flags.root_connection = self._root_connection

		return self._root_connection

	@property
	def reconnect_root_connection(self):
		self.close_connection()

		return self.root_connection

	def connect(self, db_name=None, root=False):
		from frappe.database.postgres.setup_db import get_root_connection

		self.site_config["db_host"] = self.db_host
		self.site_config["db_port"] = self.db_port

		root_conn = get_root_connection(self.db_root_username, self.db_root_password)
		self.patched_connect(root_conn, root=True)

		return root_conn

	def patched_connect(self, connection, root=False):
		import psycopg2
		from psycopg2.extensions import ISOLATION_LEVEL_REPEATABLE_READ
		from frappe.database.database import get_query_execution_timeout

		connection.cur_db_name = self.db_name

		user = self.db_root_username if root else self.db_user
		password = self.db_root_password if root else self.db_user_password

		conn = psycopg2.connect(
			"host='{}' dbname='{}' user='{}' password='{}' port={}".format(
				self.db_host, self.db_name, user, password, self.db_port
			)
		)
		conn.set_isolation_level(ISOLATION_LEVEL_REPEATABLE_READ)

		connection._conn = conn
		connection._cursor = conn.cursor()
		connection._cursor.execute("SET search_path TO %s", (self.db_schema,))

		try:
			if execution_timeout := get_query_execution_timeout():
				connection.set_execution_timeout(execution_timeout)
		except Exception as e:
			connection.logger.warning(f"Couldn't set execution timeout {e}")

	def patch_db_restore(self):
		from frappe.database.db_manager import DbManager

		if hasattr(DbManager, "_restore_database_original"):
			return

		DbManager._restore_database_original = DbManager.restore_database

		def _restore_db(cls, verbose: bool, target: str, source: str, user: str, password: str):
			res = DbManager._restore_database_original(verbose, target, source, self.db_root_username, self.db_root_password)

			if not self.is_newest_setup():
				DbConnectPatcher(self).patch()

			return res

		DbManager.restore_database = _restore_db

class DbConnectPatcher:
	def __init__(self, pg_credentials):
		self.pg_credentials = pg_credentials

	def patch(self, patch_times=1):
		self.patch_times = patch_times
		self._orig_connect = frappe.connect
		frappe.connect = self.connect

	def connect(self):
		self.patch_times = self.patch_times - 1

		self._orig_connect()

		self.pg_credentials.patched_connect(frappe.db, root=True)

		self.pg_credentials.site_config["db_schema"] = self.pg_credentials.db_schema

		if self.patch_times < 1:
			frappe.connect = self._orig_connect
