import logging
import uuid
from abc import ABC, abstractmethod
from contextlib import suppress

from .identifiers import BACKUP_TABLE_SUFFIX, TABLES_WITH_BACKUPS, check_identifiers

# The beginning and end strings of an SQL create statement
CREATE_BEGIN, CREATE_END = "CREATE TABLE IF NOT EXISTS", ");"
logger = logging.getLogger(__name__)


def find_create_statement_in_schema(schema, table, log_error=True, find_closing_bracket=False):
    """Helper-method to return the start and end positions of an SQL create statement in a given schema."""
    # The possible matches when finding the CREATE statement (with a space and opening bracket or just the bracket)
    start_statements = [f"{CREATE_BEGIN} {table} (", f"{CREATE_BEGIN} {table}("]
    start_pos, error = None, ValueError()
    for start_statement in start_statements:
        try:
            start_pos = schema.index(start_statement)
        except ValueError as e:
            error = e
            continue  # skip to next statement to attempt search
        break  # found starting-position so break loop
    # On errors when positions cannot be found, log the error (if we want to) and then raise the error
    # Start-position not found
    if not start_pos:
        if log_error:
            logger.error(f"Table `{table}` missing: given schema has different or missing CREATE statement.")
        raise error
    # Given a starting position, find where the table's create statement finishes
    try:
        end_pos = schema[start_pos:].index(CREATE_END)
    # End-position not found
    except ValueError:
        if log_error:
            logger.error(f"SQL error: could not find closing `{CREATE_END}` for table `{table}` in schema.")
        raise
    # Consider the end position to be before any foreign key statements; they might not be present so ignore ValueErrors
    if not find_closing_bracket:
        table_statement = schema[start_pos : start_pos + end_pos]
        with suppress(ValueError):
            end_pos = table_statement.index("FOREIGN KEY")
    # End position is offset by the start_pos (because index() was called from start_pos)
    return start_pos, (start_pos + end_pos)


class ThreadDB(ABC):
    """A base class for DB tasks (where the SQL statements are the same across DB engines)."""

    IS_SQL_LITE = False
    IS_POSTGRESQL = False
    # Constants to track which SQL functions have different names (between different DB engines)
    FUNC_STR_POS = "string_pos"
    FUNC_TIME_NOW = "time_now"
    FUNC_DATE_TO_STR = "to_char"

    def __init__(self, mapped_functions=None):
        # The map to keep track of SQL functions
        self._mapped_functions = {}
        # The function to find a substring position in a string
        self._mapped_functions[self.FUNC_STR_POS] = "INSTR"
        # Update mapped_functions if provided
        if mapped_functions is not None:
            self._mapped_functions.update(mapped_functions)
        # A map tp store the column names of the initial-data tables
        self._table_columns = {}

    @property
    @abstractmethod
    def query_param(self):
        """The string representing a query parameter."""

    @property
    def backup_table_suffix(self):
        """The suffix of initial-data tables."""
        return BACKUP_TABLE_SUFFIX

    @property
    def backup_table_list(self):
        """The list of initial-data tables."""
        return TABLES_WITH_BACKUPS

    @property
    def val_as_true(self):
        """The db's value for True."""
        return 1  # default as int, 1

    @property
    def val_as_false(self):
        """The db's value for False."""
        return 0  # default as int, 0

    def get_function_name(self, func_key, *args, unquote=None):
        """Function to retrieve a function name for this ThreadDB instance.
        Can take non-iterable args such that it returns the string `function(arg1, arg2, ...)`."""
        unquote = unquote or []
        # Get the function name according to the mapped_functions dictionary
        func_name = self._mapped_functions.get(func_key)

        # If there is nothing to retrieve, return None
        if func_name is None:
            return None

        # If we have args, construct the string f(a, b, ...) (where str args except fields and query params are quoted)
        if args:
            return f"{func_name}(%s)" % (
                ", ".join(
                    (f"'{x}'" if (isinstance(x, str) and (x != self.query_param) and (x not in unquote)) else str(x))
                    for x in args
                ),
            )

        # Else if no args are supplied, just return the function name
        else:
            return func_name

    @staticmethod
    def add_column_to_schema(schema, table, column, log_error=True):
        """Function to add a column to a table in a schema and return the new schema."""
        # First, find the create-table SQL statements
        _start_pos, end_pos = find_create_statement_in_schema(schema, table, log_error=log_error)
        # If the end-position is the end of the create statement, add a comma to separate from the line before
        if schema[end_pos] == ")":
            return schema[:end_pos] + ", " + column + schema[end_pos:]
        # Else, the end-position represents the end of the list of variables for the table and a comma should follow
        else:
            return schema[:end_pos] + " " + column + ", " + schema[end_pos:]

    @staticmethod
    def generate_copied_tables(schema=""):
        """Function to return a new schema that has copied structures of report-sentence tables from a given schema."""
        # The new schema to build on and return
        new_schema = ""

        # For each table that we are copying the structure of...
        for table in TABLES_WITH_BACKUPS:
            # Obtain the start and end positions of the SQL create statement for this table
            start_pos, end_pos = find_create_statement_in_schema(schema, table, find_closing_bracket=True)
            # We can now isolate just the create statement for this table
            # end_pos + len(CREATE_END) to include the end of the creation string itself (i.e. include ');' )
            create_statement = schema[start_pos : (end_pos + len(CREATE_END))]
            # Add the create statement for this table to the new schema
            new_schema += "\n\n" + create_statement

        # Now that the new schema has the tables we want copied, replace mention of the table name with '<name>_initial'
        # We want all occurrences replaced because of foreign key constraints
        for table in TABLES_WITH_BACKUPS:
            new_schema = new_schema.replace(table, f"{table}{BACKUP_TABLE_SUFFIX}")

        # Return the new schema
        return new_schema.strip()

    @abstractmethod
    async def build(self, schema, is_partial=False):
        """Method to build the db given a schema."""

    @abstractmethod
    async def _get_column_names(self, sql):
        """Method to get column names for data retrieved by a given SQL statement."""

    @abstractmethod
    async def _execute_select(self, sql, parameters=None, single_col=False, on_fetch=None):
        """Method to connect to the db and execute an SQL SELECT query."""

    @abstractmethod
    async def _execute_insert(self, sql, data):
        """Method to connect to the db and execute an SQL INSERT statement."""

    @abstractmethod
    async def _execute_update(self, sql, data):
        """Method to connect to the db and execute an SQL UPDATE statement."""

    @abstractmethod
    async def run_sql_list(self, sql_list=None, return_success=True):
        """Method to connect to the db and execute a list of SQL statements in a single transaction."""

    async def raw_select(self, sql, parameters=None, single_col=False):
        """Method to run a constructed SQL SELECT query."""
        return await self._execute_select(sql, parameters=parameters, single_col=single_col)

    def sql_date_field_to_str(self, sql, field_name_as=None, str_suffix=False):
        """Method that given sql for a date field, converts it into a statement that returns the field as a string."""
        # We don't want the column labelled as 'to_char'
        if not field_name_as:
            # If a new field name has not been provided, look for last '.' and take field name after this position
            field_name_pos = sql.rfind(".")
            if field_name_pos > -1:
                field_name_as = sql[field_name_pos + 1 :]

        # New field name is what has been provided, calculated or the original sql given
        field_name_as = field_name_as or sql
        # If we are adding str at the end, do this (useful when SELECT *, to_char(... to prevent duplicate column names)

        if str_suffix:
            field_name_as += "_str"

        # Construct and return sql statement
        converter = self.get_function_name(self.FUNC_DATE_TO_STR, sql, "YYYY-MM-DD", unquote=[sql])
        return f"{converter or sql} AS {field_name_as}"

    @staticmethod
    def _check_method_parameters(table, data, data_allowed_as_none=False, method_name="unspecified"):
        """Function to check parameters passed to CRUD methods."""
        # Check the table is a string
        if not isinstance(table, str):
            raise TypeError(f"Non-string arg passed for table in ThreadDB.{method_name}(): {table}")

        # Proceed with checks if data is non-None but allowed to be so
        if data_allowed_as_none and data is None:
            return

        # Check values passed to this method are dictionaries (column=value key-val pairs)
        if not isinstance(data, dict):
            raise TypeError(f"Non-dictionary arg passed in ThreadDB.{method_name}(table={table}): {data}")

        # If the data is not allowed to be None (or empty), check data has been provided
        if (not data_allowed_as_none) and (not len(data)):
            raise ValueError(f"Non-empty-dictionary must be passed in ThreadDB.{method_name}(table={table})")

    async def get(self, table, equal=None, not_equal=None, order_by_asc=None, order_by_desc=None):
        """Method to return values from a db table optionally based on equals or not-equals criteria."""
        # Check values passed to this method are valid
        for param in [equal, not_equal, order_by_asc, order_by_desc]:
            # Allow None values as we do checks for this but non-None values should be dictionaries
            self._check_method_parameters(table, param, data_allowed_as_none=True, method_name="get")

        # A column of None is skipped below, so does not need checking
        criteria_columns = [
            column for param in (equal, not_equal, order_by_asc, order_by_desc) for column in (param or {})
        ]
        check_identifiers(table, [column for column in criteria_columns if column is not None])

        # Proceed with method
        sql = f"SELECT * FROM {table}"

        # Define all_params dictionary (for equal and not_equal to be None-checked and combined)
        # all_ordering dictionary (for ASC and DESC ordering combined) and qparams list
        all_params, all_ordering, qparams = {}, {}, []

        # Append to all_params equal and not_equal if not None
        all_params.update({"equal": equal} if equal else {})
        all_params.update({"not_equal": not_equal} if not_equal else {})

        # Do the same for the ordering dictionaries
        all_ordering.update({"asc": order_by_asc} if order_by_asc else {})
        all_ordering.update({"desc": order_by_desc} if order_by_desc else {})

        # For each of the equal and not_equal parameters, build SQL query
        count = 0
        for eq, criteria in all_params.items():
            for where, value in criteria.items():
                # If there is a column we want to specify WHERE criteria for
                if where is not None:
                    # If this is our first criteria we are adding, we need the WHERE keyword, else adding AND
                    sql += " AND" if count > 0 else " WHERE"
                    if value is None:
                        # Do a NULL check for the column
                        sql += f" {where} IS{' NOT' if eq == 'not_equal' else ''} NULL"
                    else:
                        # Add the ! for != if this is a not-equals check
                        sql += f" {where} {'!' if eq == 'not_equal' else ''}= {self.query_param}"
                        qparams.append(value)
                    count += 1

        # For each of the ordering parameters, build the ORDER BY clause of the SQL query
        count = 0
        for order_by, criteria in all_ordering.items():
            for where, value in criteria.items():
                # If there is a column we want to specify ordering for
                if where is not None:
                    # If this is our first column we are adding, we need the ORDER BY part, else add separating comma
                    sql += "," if count > 0 else " ORDER BY"
                    # If the boolean value for this column to be ordered is True...
                    if value:
                        # Add column name and ASC/DESC criteria
                        sql += f" {where} {order_by.upper()}"
                    count += 1

        # After the SQL query has been formed, execute it
        return await self._execute_select(sql, parameters=qparams)

    async def get_column_as_list(self, table, column):
        """Method to return a column from a db table as a list."""
        check_identifiers(table, [column])
        return await self.raw_select(f"SELECT {column} FROM {table}", single_col=True)

    async def get_dict_value_as_key(self, column_key, table=None, columns=None, sql=None, sql_params=None):
        """Method to return a dictionary of results where the key is a column's value.
        Ideally, we'd want to use Pivot tables, but you need to know the column-values in advance."""

        def on_fetch(results):
            # Use the column-value as the key rather than the column-name
            converted = {}
            for ix in results:
                temp_dict = dict(ix)
                temp_key = temp_dict.pop(column_key)
                converted[temp_key] = temp_dict
            return converted

        if not sql:  # if no SQL was provided, construct one
            # The columns can be a list or a comma-separated string
            if isinstance(columns, str):
                columns = [column.strip() for column in columns.split(",")]
            elif not isinstance(columns, list):
                raise TypeError("Argument `columns` should be str or list.")
            # Need to add the column-key to the query, so we get the values for that column
            columns = [*columns, column_key]
            check_identifiers(table, columns)
            sql = f"SELECT {', '.join(columns)} FROM {table}"
        return await self._execute_select(sql, parameters=sql_params, on_fetch=on_fetch)

    async def initialise_column_names(self):
        """Method to initialise the map used to store column names for the db tables."""
        # We currently only care about storing initial data table columns for INSERT INTO SELECT statements
        for table in TABLES_WITH_BACKUPS:
            # Access no data but select all columns for the given table
            sql = f"SELECT * FROM {table} LIMIT 0"
            # Update map with the list of columns obtained from this SQL statement
            self._table_columns[table] = await self._get_column_names(sql)

    def get_column_names_from_table(self, table):
        """Method to return the list of columns from a db table."""
        return self._table_columns.get(table, [])

    async def insert(self, table, data, return_sql=False):
        """Method to insert data into a table of the db."""
        # Check values passed to this method are valid
        self._check_method_parameters(table, data, method_name="insert")
        check_identifiers(table, data)
        # For the INSERT statement, construct the strings `col1, col2, ...` and `<query_param>, <query_param>, ...`
        columns = ", ".join(data.keys())
        temp = ["NULL" if v is None else self.query_param for v in data.values()]
        placeholders = ", ".join(temp)
        # Construct the SQL statement using the comma-separated strings created above
        sql = f"INSERT INTO {table} ({columns}) VALUES ({placeholders})"
        # Filter out null values to match number of query parameters
        non_null = [v for v in data.values() if v is not None]
        # Return the SQL statement as-is if requested
        if return_sql:
            return (sql, tuple(non_null))
        # Else execute the SQL INSERT statement
        return await self._execute_insert(sql, non_null)

    async def insert_generate_uid(self, table, data, id_field="uid", return_sql=False):
        """Method to generate an ID value whilst inserting into db."""
        # Check values passed to this method are valid
        self._check_method_parameters(table, data, method_name="insert_generate_uid")
        # Update the ID field in data to be a generated UID
        data[id_field] = str(uuid.uuid4())
        # Execute the insertion
        result = await self.insert(table, data, return_sql=return_sql)
        # Return the ID value used for insertion if not returning the SQL query itself
        return result if return_sql else data[id_field]

    async def insert_with_backup(self, table, data, id_field="uid"):
        """Function to insert data into its relevant table and its backup (*_initial) table."""
        # Check values passed to this method are valid
        self._check_method_parameters(table, data, method_name="insert_with_backup")
        # Check both tables before inserting into either, so a table without a backup is not left with a lone record
        backup_table = f"{table}{BACKUP_TABLE_SUFFIX}"
        for name in (table, backup_table):
            check_identifiers(name, [*data, id_field])
        # Insert the data into the table and obtain the ID to return
        record_id = await self.insert_generate_uid(table, data, id_field=id_field)
        # Make a copy of the data to update the ID
        copied_data = dict(data)
        copied_data[id_field] = record_id
        # Insert the copied data into the backup table
        await self.insert(backup_table, copied_data)
        # Return the ID for the two records
        return record_id

    async def update(self, table, where=None, data=None, return_sql=False):
        """Method to update rows from a table of the db."""
        # Check values passed to this method are valid
        self._check_method_parameters(table, data, method_name="update")
        self._check_method_parameters(table, where, method_name="update")
        check_identifiers(table, [*data, *where])

        # The list of query parameters
        qparams = []

        # Our SQL statement and optional WHERE clause
        sql, where_suffix = f"UPDATE {table} SET", ""

        # Appending the SET terms; keep a count
        for count, (k, v) in enumerate(data.items()):
            # If this is our 2nd (or greater) SET term, separate with a comma
            sql += "," if count > 0 else ""
            if v is None:
                # Add setting as NULL for this column
                sql += f" {k} = NULL"
            else:
                # Add this current term to the SQL statement substituting the values with query parameters
                sql += f" {k} = {self.query_param}"
                # Update qparams for this value to be substituted
                qparams.append(v)

        # Appending the WHERE terms; keep a count
        for count, (wk, wv) in enumerate(where.items()):
            # If this is our 2nd (or greater) WHERE term, separate with an AND
            where_suffix += " AND" if count > 0 else ""
            if wv is None:
                # Add NULL-check for this column
                where_suffix += f" {wk} IS NULL"
            else:
                # Add this current term like before
                where_suffix += f" {wk} = {self.query_param}"
                # Update qparams for this value to be substituted
                qparams.append(wv)

        # Finalise WHERE clause if we had items added to it
        where_suffix = "" if where_suffix == "" else " WHERE" + where_suffix

        # Add the WHERE clause to the SQL statement
        sql += where_suffix
        if return_sql:
            return (sql, tuple(qparams))

        # Run the statement by passing qparams as parameters
        return await self._execute_update(sql, qparams)

    async def delete(self, table, data, return_sql=False):
        """Method to delete rows from a table of the db."""
        # Check values passed to this method are valid
        self._check_method_parameters(table, data, method_name="delete")
        check_identifiers(table, data)
        sql = f"DELETE FROM {table}"
        qparams = []

        # Construct the WHERE clause using the data
        for count, (k, v) in enumerate(data.items()):
            # If this is our first criteria we are adding, we need the WHERE keyword, else adding AND
            sql += " AND" if count > 0 else " WHERE"
            if v is None:
                # Do a NULL check for the column
                sql += f" {k} IS NULL"
            else:
                # Add the ! for != if this is a not-equals check
                sql += f" {k} = {self.query_param}"
                qparams.append(v)

        if return_sql:
            return (sql, tuple(qparams))
        # Run the statement by passing qparams as parameters
        return await self._execute_update(sql, qparams)
