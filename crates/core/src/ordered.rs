//! A map that remembers the order in which its keys were added.

use std::collections::{BTreeMap, HashMap};

/// A map from text that iterates in the order in which the keys were added.
///
/// Setting a key again keeps its place; a key that was removed and comes back goes to the end.
#[derive(Clone, Debug)]
pub struct OrderedMap<T> {
    places: HashMap<String, u64>,
    items: BTreeMap<u64, (String, T)>,
    next: u64,
}

impl<T> Default for OrderedMap<T> {
    fn default() -> Self {
        Self {
            places: HashMap::new(),
            items: BTreeMap::new(),
            next: 0,
        }
    }
}

impl<T> OrderedMap<T> {
    /// The value of a key.
    #[must_use]
    pub fn get(&self, key: &str) -> Option<&T> {
        self.items.get(self.places.get(key)?).map(|(_, item)| item)
    }

    /// The value of a key, to change.
    pub fn get_mut(&mut self, key: &str) -> Option<&mut T> {
        let place = self.places.get(key)?;
        self.items.get_mut(place).map(|(_, item)| item)
    }

    /// Reports whether a key is present.
    #[must_use]
    pub fn contains(&self, key: &str) -> bool {
        self.places.contains_key(key)
    }

    /// Sets a key.
    pub fn insert(&mut self, key: &str, item: T) {
        let place = self.place(key);
        self.items.insert(place, (key.to_owned(), item));
    }

    /// The place of a key, which is the next free one for a new key.
    fn place(&mut self, key: &str) -> u64 {
        if let Some(place) = self.places.get(key) {
            return *place;
        }
        self.next += 1;
        self.places.insert(key.to_owned(), self.next);
        self.next
    }

    /// Takes a key out and returns its value.
    pub fn remove(&mut self, key: &str) -> Option<T> {
        let place = self.places.remove(key)?;
        self.items.remove(&place).map(|(_, item)| item)
    }

    /// The number of keys.
    #[must_use]
    pub fn len(&self) -> usize {
        self.items.len()
    }

    /// Reports whether there are no keys.
    #[must_use]
    pub fn is_empty(&self) -> bool {
        self.items.is_empty()
    }

    /// The keys with their values, in order.
    pub fn iter(&self) -> impl Iterator<Item = (&str, &T)> {
        self.items.values().map(|(key, item)| (key.as_str(), item))
    }

    /// The keys, in order.
    pub fn keys(&self) -> impl Iterator<Item = &str> {
        self.iter().map(|(key, _)| key)
    }

    /// The values, in the order of their keys.
    pub fn values(&self) -> impl Iterator<Item = &T> {
        self.iter().map(|(_, item)| item)
    }
}

impl<T: Default> OrderedMap<T> {
    /// The value of a key, which is added first when it is missing.
    pub fn entry(&mut self, key: &str) -> &mut T {
        let place = self.place(key);
        let item = self.items.entry(place);
        &mut item.or_insert_with(|| (key.to_owned(), T::default())).1
    }
}

#[cfg(test)]
mod tests {
    use super::OrderedMap;

    #[test]
    fn keys_stay_in_the_order_they_were_added() {
        let mut map = OrderedMap::default();
        for (key, value) in [("b", 1), ("a", 2), ("c", 3), ("b", 4)] {
            map.insert(key, value);
        }
        assert_eq!(
            map.iter().collect::<Vec<_>>(),
            [("b", &4), ("a", &2), ("c", &3)]
        );
        assert_eq!(map.remove("b"), Some(4));
        assert_eq!(map.remove("b"), None);
        *map.entry("b") += 5;
        *map.entry("a") += 5;
        assert_eq!(
            map.iter().collect::<Vec<_>>(),
            [("a", &7), ("c", &3), ("b", &5)]
        );
        assert_eq!(
            (map.len(), map.contains("b"), map.get("d")),
            (3, true, None)
        );
    }
}
