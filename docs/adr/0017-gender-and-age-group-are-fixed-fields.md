# Gender and age group are fixed fields, not Attributes

Gender and age group are built-in fields with a fixed set of values, defaulted on the Product class and overridable per Product. Descriptive properties are otherwise Owner-defined Attributes (see 0003), but these two are read by the Product feed, which needs known names and values that an Owner cannot rename or delete.
